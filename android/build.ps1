param(
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$Jdk = $env:JAVA_HOME,
    [string]$Gradle = 'gradle',
    [switch]$Release
)
$ErrorActionPreference = 'Stop'
if ($Sdk) { $env:ANDROID_HOME = $Sdk }
if ($Jdk) { $env:JAVA_HOME = $Jdk }
$buildType = if ($Release) { 'release' } else { 'debug' }
$task = if ($Release) { 'assembleRelease' } else { 'assembleDebug' }
if ($Release) {
    foreach ($key in 'ARK_SIGNING_STORE','ARK_SIGNING_STORE_PASSWORD','ARK_SIGNING_ALIAS','ARK_SIGNING_KEY_PASSWORD') {
        if (![Environment]::GetEnvironmentVariable($key)) { throw "正式签名配置缺少 $key" }
    }
}
# Unity supplies Gradle as launcher JARs on some Windows installations.
if ($Gradle.EndsWith('.jar')) {
    & "$Jdk/bin/java.exe" -classpath $Gradle org.gradle.launcher.GradleMain -p $PSScriptRoot $task
} else {
    & $Gradle -p $PSScriptRoot $task
}
if ($LASTEXITCODE -ne 0) { throw "Gradle failed ($LASTEXITCODE)" }
$apk = Get-ChildItem "$PSScriptRoot/build/outputs/apk/$buildType/*.apk" | Select-Object -First 1
$name = if ($Release) { 'ark-observer-android.apk' } else { 'ark-observer.apk' }
Copy-Item -LiteralPath $apk.FullName -Destination "$PSScriptRoot/build/$name" -Force
