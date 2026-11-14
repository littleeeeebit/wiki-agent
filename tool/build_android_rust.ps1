$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$android = Join-Path $repo 'android'
$ndk = Join-Path $env:ANDROID_HOME 'ndk/27.2.12479018'
if (-not (Test-Path $ndk)) { throw 'Install Android NDK 27.2.12479018; see docs/mobile.md.' }
$bin = Join-Path $ndk 'toolchains/llvm/prebuilt/windows-x86_64/bin'
$generated = Join-Path $android 'app/src/main/java/dev/wikiagent/mobile/generated'
New-Item $generated -ItemType Directory -Force | Out-Null

$variables = @{
    WRY_ANDROID_PACKAGE = 'dev.wikiagent.mobile'
    TAURI_ANDROID_PACKAGE_UNESCAPED = 'dev.wikiagent.mobile'
    WRY_ANDROID_LIBRARY = 'wiki_agent_mobile'
    TAURI_ANDROID_PROJECT_PATH = $android
    WRY_ANDROID_KOTLIN_FILES_OUT_DIR = $generated
}
$targets = @(
    @('aarch64-linux-android', 'aarch64-linux-android', 'arm64-v8a'),
    @('armv7-linux-androideabi', 'armv7a-linux-androideabi', 'armeabi-v7a'),
    @('x86_64-linux-android', 'x86_64-linux-android', 'x86_64'),
    @('i686-linux-android', 'i686-linux-android', 'x86')
)
foreach ($target in $targets) {
    $variables[('CARGO_TARGET_' + $target[0].ToUpper().Replace('-', '_') + '_LINKER')] = Join-Path $bin ($target[1] + '26-clang.cmd')
    $variables[('CC_' + $target[0].Replace('-', '_'))] = Join-Path $bin ($target[1] + '26-clang.cmd')
    $variables[('AR_' + $target[0].Replace('-', '_'))] = Join-Path $bin 'llvm-ar.exe'
}
$previous = @{}
try {
    foreach ($name in $variables.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $variables[$name], 'Process')
    }
    foreach ($target in $targets) {
        & cargo build --locked --release --manifest-path (Join-Path $android 'tauri/Cargo.toml') --target $target[0]
        if ($LASTEXITCODE -ne 0) { throw "Tauri Android compilation failed: $($target[0])" }
        $library = Join-Path $android ('tauri/target/' + $target[0] + '/release/libwiki_agent_mobile.so')
        $segments = (& (Join-Path $bin 'llvm-readelf.exe') -lW $library) -join "`n"
        if ($LASTEXITCODE -ne 0) { throw "Cannot inspect ELF alignment: $($target[0])" }
        $loads = [regex]::Matches($segments, '(?m)^\s*LOAD\s+.*\s+0x([0-9a-f]+)\s*$')
        if ($loads.Count -eq 0) { throw "Missing ELF load segments: $($target[0])" }
        foreach ($load in $loads) {
            if ([Convert]::ToInt64($load.Groups[1].Value, 16) -lt 16384) {
                throw "ELF load segment is not 16 KB aligned: $($target[0])"
            }
        }
        $destination = Join-Path $android ('app/src/main/jniLibs/' + $target[2])
        New-Item $destination -ItemType Directory -Force | Out-Null
        Copy-Item $library $destination -Force
    }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
