param(
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$Jdk = $env:JAVA_HOME,
    [string]$Gradle = 'gradle'
)
$ErrorActionPreference = 'Stop'
if ($Sdk) { $env:ANDROID_HOME = $Sdk }
if ($Jdk) { $env:JAVA_HOME = $Jdk }
# Unity supplies Gradle as launcher JARs on some Windows installations.
if ($Gradle.EndsWith('.jar')) {
    & "$Jdk/bin/java.exe" -classpath $Gradle org.gradle.launcher.GradleMain -p $PSScriptRoot assembleDebug
} else {
    & $Gradle -p $PSScriptRoot assembleDebug
}
if ($LASTEXITCODE -ne 0) { throw "Gradle failed ($LASTEXITCODE)" }
$apk = Get-ChildItem "$PSScriptRoot/build/outputs/apk/debug/*.apk" | Select-Object -First 1
Copy-Item -LiteralPath $apk.FullName -Destination "$PSScriptRoot/build/ark-observer.apk" -Force
