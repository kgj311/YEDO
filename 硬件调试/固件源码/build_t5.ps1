$ErrorActionPreference = 'Stop'
$tooling = Join-Path $env:LOCALAPPDATA 'baton-duet\tooling'
$flags = 'appBuild.flags=@{build.path}/tuyaTmp/appConfig/appBuildDefine.txt "-I{runtime.platform.path}/cores/tuya_open/api/deprecated"'
& "$tooling\arduino-cli.exe" compile --fqbn tuya_open:tuya_open:TUYA_T5AI_CORE --build-property $flags --build-path "$tooling\build-t5-imu" --output-dir "$tooling\bin-t5-imu" "$PSScriptRoot\mpu6050_wifi"
exit $LASTEXITCODE
