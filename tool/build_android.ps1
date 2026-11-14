$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } elseif ($env:ANDROID_SDK_ROOT) {
    $env:ANDROID_SDK_ROOT
} else { Join-Path $repo 'raw/android-sdk' }
$jdk = if ($env:JAVA_HOME) { $env:JAVA_HOME } else {
    $local = Get-ChildItem (Join-Path $repo 'raw/jdk-17') -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($local) { $local.FullName } else { '' }
}

if (-not (Test-Path (Join-Path $sdk 'platforms/android-36'))) {
    throw 'Android SDK 36가 없습니다. docs/mobile.md의 APK 빌드 준비를 먼저 따르세요.'
}
if (-not (Test-Path (Join-Path $sdk 'build-tools/36.0.0/apksigner.bat'))) {
    throw 'Android build-tools 36.0.0이 필요합니다.'
}
if (-not $jdk -or -not (Test-Path (Join-Path $jdk 'bin/java.exe'))) {
    throw 'JDK 17이 없습니다. docs/mobile.md의 APK 빌드 준비를 먼저 따르세요.'
}
$version = (& (Join-Path $jdk 'bin/java.exe') --version | Select-Object -First 1) -join ''
if ($version -notmatch '^(?:openjdk|java) (?<major>\d+)' -or [int]$Matches.major -lt 17) {
    throw "JDK 17 이상이 필요합니다. 현재: $version"
}

$env:ANDROID_HOME = $sdk
$env:JAVA_HOME = $jdk
$previousKeystore = $env:WIKI_ANDROID_KEYSTORE
$previousPassword = $env:WIKI_ANDROID_KEY_PASSWORD
try {
    if (-not $env:WIKI_ANDROID_KEYSTORE) {
        $signing = Join-Path $repo 'raw/android-signing'
        $keystore = Join-Path $signing 'release.p12'
        $passwordFile = Join-Path $signing 'password.dpapi'
        if ((Test-Path $keystore) -and (Test-Path $passwordFile)) {
            $protected = Get-Content $passwordFile -Raw | ConvertTo-SecureString
            $credential = [PSCredential]::new('wiki-agent', $protected)
            $env:WIKI_ANDROID_KEY_PASSWORD = $credential.GetNetworkCredential().Password
        } else {
            throw 'Restore the existing release.p12 and password.dpapi; a replacement production key will not be generated.'
        }
        $env:WIKI_ANDROID_KEYSTORE = $keystore
    } elseif (-not $env:WIKI_ANDROID_KEY_PASSWORD) {
        throw '외부 서명 키에는 WIKI_ANDROID_KEY_PASSWORD가 필요합니다.'
    }

    & (Join-Path $PSScriptRoot 'build_android_rust.ps1')
    & (Join-Path $repo 'android/gradlew.bat') -p (Join-Path $repo 'android') clean testReleaseUnitTest lintRelease assembleRelease bundleRelease
    if ($LASTEXITCODE -ne 0) { throw 'Android 릴리스 빌드가 실패했습니다.' }

    $built = Join-Path $repo 'android/app/build/outputs/apk/release/app-release.apk'
    $buildTools = Join-Path $sdk 'build-tools/36.0.0'
    $signature = (& (Join-Path $buildTools 'apksigner.bat') verify --verbose --print-certs $built) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'APK 서명 검증이 실패했습니다.' }
    $expectedSigner = (Get-Content (Join-Path $repo 'android/release-signing.sha256') -Raw).Trim()
    if ($signature -notmatch ('certificate SHA-256 digest: ' + [regex]::Escape($expectedSigner)) `
            -or $signature -notmatch 'Verified using v2 scheme.*true' -or $signature -notmatch 'Verified using v3 scheme.*true') {
        throw 'The APK must retain the production signing certificate and v2/v3 signatures.'
    }
    & (Join-Path $buildTools 'zipalign.exe') -c -P 16 4 $built
    if ($LASTEXITCODE -ne 0) { throw 'APK 정렬 검증이 실패했습니다.' }
    $badging = (& (Join-Path $buildTools 'aapt.exe') dump badging $built) -join "`n"
    if ($LASTEXITCODE -ne 0 -or $badging -match 'application-debuggable' -or $badging -notmatch "targetSdkVersion:'36'" `
            -or $badging -notmatch "package: name='dev.wikiagent.mobile' versionCode='6' versionName='0.1.5'") {
        throw '배포 APK는 디버그가 꺼져 있고 API 36을 대상으로 해야 합니다.'
    }
    $permissions = (& (Join-Path $buildTools 'aapt.exe') dump permissions $built) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'APK 권한을 확인하지 못했습니다.' }
    $receiverPermission = 'dev.wikiagent.mobile.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION'
    $manifest = (& (Join-Path $buildTools 'aapt.exe') dump xmltree $built AndroidManifest.xml) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect APK permission declarations.' }
    $definitions = [regex]::Split($manifest, '(?m)(?=^\s*E: )')
    $receiverGuard = $definitions | Where-Object {
        $_ -match '^\s*E: permission ' -and $_ -match [regex]::Escape('="' + $receiverPermission + '"') `
            -and $_ -match 'android:protectionLevel.*=\(type 0x11\)0x2\s*$'
    }
    if (-not $receiverGuard) { throw 'The AndroidX private receiver permission must be signature-only.' }
    foreach ($match in [regex]::Matches($permissions, "uses-permission: name='([^']+)'")) {
        if ($match.Groups[1].Value -notin @('android.permission.INTERNET', 'android.permission.ACCESS_NETWORK_STATE', $receiverPermission)) {
            throw "APK에 예상하지 않은 권한이 있습니다: $($match.Groups[1].Value)"
        }
    }

    # Runtime data, not scratch: after-merge clears artifacts/ and the server serves this file.
    $artifact = Join-Path $repo 'raw/android/wiki-agent.apk'
    $bundle = Join-Path $repo 'raw/android/wiki-agent.aab'
    New-Item (Split-Path -Parent $artifact) -ItemType Directory -Force | Out-Null
    # Keep the signed predecessor for upgrade acceptance; never uninstall to test continuity.
    if (Test-Path $artifact) {
        $oldBadging = (& (Join-Path $buildTools 'aapt.exe') dump badging $artifact) -join "`n"
        if ($LASTEXITCODE -ne 0) { throw 'Cannot identify the previously served APK.' }
        if ($oldBadging -match "versionCode='5'") {
            $predecessor = Join-Path $repo 'raw/android/pre-tauri-0.1.4.apk'
            if (-not (Test-Path $predecessor)) { Copy-Item $artifact $predecessor }
        }
    }
    Copy-Item $built $artifact -Force
    Copy-Item (Join-Path $repo 'android/app/build/outputs/bundle/release/app-release.aab') $bundle -Force
    Write-Host "APK: $artifact"
    Write-Host "AAB: $bundle"
} finally {
    $env:WIKI_ANDROID_KEYSTORE = $previousKeystore
    $env:WIKI_ANDROID_KEY_PASSWORD = $previousPassword
}
