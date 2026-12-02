$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$android = Join-Path $repo 'android'
$ndk = Join-Path $env:ANDROID_HOME 'ndk/27.2.12479018'
if (-not (Test-Path $ndk)) { throw 'Install Android NDK 27.2.12479018; see docs/mobile.md.' }
$bin = Join-Path $ndk 'toolchains/llvm/prebuilt/windows-x86_64/bin'

function Build-Path([string]$relative) {
    $path = [IO.Path]::GetFullPath((Join-Path $android $relative))
    if (!$path.StartsWith($android + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Generated path is outside the Android project: $relative"
    }
    for ($parent = $path; $parent; $parent = [IO.Path]::GetDirectoryName($parent)) {
        $item = Get-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Generated path crosses a linked item: $relative"
        }
    }
    return $path
}

$generated = Build-Path 'app/src/main/java/dev/wikiagent/mobile/generated'
$libraries = Build-Path 'app/src/main/jniLibs'
$targetDir = Build-Path 'tauri/target'
$manifest = Join-Path $android 'tauri/Cargo.toml'

# Gradle uses these ignored inputs as source and does not remove them on clean.
$inputs = @($generated, $libraries) + @('tauri.settings.gradle', 'app/tauri.build.gradle.kts', 'app/proguard-tauri.pro' |
    ForEach-Object { Build-Path $_ })
foreach ($path in $inputs) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if (!$item) { continue }
    $directory = $path -in @($generated, $libraries)
    if ($item.PSIsContainer -ne $directory -or ($directory -and (Get-ChildItem -LiteralPath $path -Recurse -Force |
            Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint } | Select-Object -First 1))) {
        throw "Unexpected item in generated Android build inputs: $path"
    }
    Remove-Item -LiteralPath $path -Recurse:$directory -Force
}
New-Item -Path $generated -ItemType Directory | Out-Null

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
        # These build scripts write Gradle inputs outside Cargo's target directory.
        & cargo clean --locked --release --manifest-path $manifest --target-dir $targetDir --target $target[0] -p wry -p tauri -p wiki-agent-mobile
        if ($LASTEXITCODE -ne 0) { throw "Cannot reset Android code generators: $($target[0])" }
        & cargo build --locked --release --manifest-path $manifest --target-dir $targetDir --target $target[0]
        if ($LASTEXITCODE -ne 0) { throw "Tauri Android compilation failed: $($target[0])" }
        $library = Join-Path $targetDir ($target[0] + '/release/libwiki_agent_mobile.so')
        $segments = (& (Join-Path $bin 'llvm-readelf.exe') -lW $library) -join "`n"
        if ($LASTEXITCODE -ne 0) { throw "Cannot inspect ELF alignment: $($target[0])" }
        $loads = [regex]::Matches($segments, '(?m)^\s*LOAD\s+.*\s+0x([0-9a-f]+)\s*$')
        if ($loads.Count -eq 0) { throw "Missing ELF load segments: $($target[0])" }
        foreach ($load in $loads) {
            if ([Convert]::ToInt64($load.Groups[1].Value, 16) -lt 16384) {
                throw "ELF load segment is not 16 KB aligned: $($target[0])"
            }
        }
        $destination = Join-Path $libraries $target[2]
        New-Item $destination -ItemType Directory -Force | Out-Null
        Copy-Item $library $destination -Force
    }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
