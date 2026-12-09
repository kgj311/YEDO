# 六轴传感器无线联调

## 双棒独立供电与实时显示

两块现场 T5 均已装入 `Baton-IMU` 固件。每根棒的六轴模块分别接本板的 3V3、GND、P21（SDA）、P22（SCL）。两板可各接持续供电的 5 V USB 电源。电脑打开蓝牙，从本目录启动一次双棒接收器，再打开 [双棒实时姿态](http://127.0.0.1:8766/duet)。

```powershell
Set-Location 'E:\A_WorkSpace\heikesong\mpu6050-wifi-test'
& "$env:TEMP\esp32-pc-radio-venv\Scripts\python.exe" view_pose.py --duet
```

一号固定对应 `BC:35:1E:41:24:A1`，二号固定对应 `00:33:7A:CD:58:EB`。两栏各自显示蓝牙连接、三维模型、XYZ 方向、采样速率和六轴读数。重上电后软件按原地址重连。各棒静置约 1.5 秒完成校准，分别选择安装轴和设置参考方向。

“已连接 · 等待采样”表示蓝牙连接已建立，尚未收到有效六轴帧。此时检查该棒模块的供电、接线和排针接触；“静止校准中”表示已经收到六轴数据。单棒和双棒接收器默认使用同一网页端口，切换模式时先退出正在运行的接收器。

## RGB 灯管与前端命中接口

二号棒的双色灯接 GND、P25（绿）和 P26（红）。上电等待电脑时红灯呼吸，电脑订阅六轴通知并写入心跳后绿灯呼吸。每轮约 3 秒，前 1.5 秒渐亮、后 1.5 秒渐暗。蓝牙断开或 4.5 秒未收到心跳时恢复红灯呼吸。命中时绿灯快闪两下，每次亮 50 ms，随后从暗处恢复呼吸。板端逐帧采样与归中键继续运行。

前端调用时取本次 `GET /poses` 返回的那根棒的 `device` 和非空 `lightLink`。游戏判为 Perfect 或 Good 时，向同源 `POST /feedback/hit` 发送 JSON。不同端口开发时，将 `/feedback` 和 `/pose` 都代理到 `http://127.0.0.1:8766`。

```js
async function showHit(board, session, seq) {
  const response = await fetch('/feedback/hit', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({device: board.device, lightLink: board.lightLink, session, seq})
  });
  if (!response.ok) throw new Error('灯效回令 HTTP ' + response.status);
  return response.json();
}
```

每局用独立的 session 字符串（1–64 字符），seq 取该棒在该局递增的正整数命中序号。HTTP 200 返回 device、session、seq 和板端完成灯效的毫秒数 appliedMs。同一命中重试使用同一组参数，可以用返回值核对回执。按棒按序投递，不要让灯效阻塞计分或发声。旧连接或旧序号返回 409，未收到板端回执返回 503。重连时读取新的 lightLink，仅发送新命中。旧固件的 lightLink 为 null。使用网页归中或只移动模型都不会自动触发命中灯效。

## 现场 T5 指挥棒 · 蓝牙三维姿态

第一块 T5 的接线为 3V3、GND、P21（SDA）、P22（SCL）。模块在地址 `0x68` 应答，身份寄存器实读 `0x70`，对应 MPU-6500。固件同时支持身份值为 `0x68` 的 MPU-6050。程序以 ±8 g、±1000 °/s 量程采样，目标 50 Hz，通过蓝牙通知和 115200 波特率串口同时输出。串口 CSV 的首字段沿用既有协议名 `MPU6050`。

给板供电，在本目录用装有 Bleak 的 Python 执行下列命令，打开 [本机姿态页](http://127.0.0.1:8766/)。本次现场使用的 Python 环境如下。

```powershell
Set-Location 'E:\A_WorkSpace\heikesong\mpu6050-wifi-test'
& "$env:TEMP\esp32-pc-radio-venv\Scripts\python.exe" view_pose.py --device BC:35:1E:41:24:A1
```

1. 启动或长时间断流重连后，将棒静置约 1.5 秒。接收器以重力方向初始化倾斜角并估计陀螺仪零偏，随后按板端采样时间积分四元数，用重力缓慢修正倾斜。
2. 在“传感器朝向棒尖的轴”选择从棒柄指向棒尖的模块丝印轴，初始为 `+X`。把棒尖水平对准选定参考方向，点击“将当前水平朝向设为 +X”。界面显示棒尖单位向量，Z 朝上，X/Y 在水平面内。六轴传感器没有绝对航向参考，长时间演示可重新归零。模型的手柄固定在原点。
3. 缓慢把棒尖从水平抬到竖直向上，预期 Z 从接近 0 升到接近 +1。回到水平后，沿桌面转向约 90°，预期水平分量由 X 转到 Y 或 −Y。

若需检查串口，改用 `view_pose.py --serial COM12`（需 pyserial）。使用下方 ESP32 Wi-Fi 固件时可用 `view_pose.py --udp 4210`。同一端口同时运行一个接收器。T5 固件可在本目录用 `.\build_t5.ps1` 重新编译，QIO 镜像位于 `%LOCALAPPDATA%\baton-duet\tooling\bin-t5-imu`。

## ESP32 + MPU6050 杜邦线测试

先用一块板和一个已焊排针的 MPU6050 模块（常见为 GY-521）测试。ESP32 每 20 ms 读一次三轴加速度和三轴角速度，通过局域网向电脑的 UDP 4210 端口推送。串口同时显示读数，方便判断问题出在接线还是网络。第二块板可烧同一份程序，每块用自己的 Wi-Fi MAC 标识。

原项目的鼓棒通过 SPI 读取 ICM-42688-P，在棒上判断击打，通过 ESP-NOW 把事件交给 Hub，电脑端从 Hub 的 USB 串口接收事件。本测试直接把六轴采样送到下面的 Python 接收器。[上游鼓棒固件](https://github.com/Arpanmondalz/Space-Drums-2.0/blob/a06881e8280df9cf9f62c5e1033efb70c6f476fd/firmware/stick_firmware.ino) · [上游 Hub 固件](https://github.com/Arpanmondalz/Space-Drums-2.0/blob/a06881e8280df9cf9f62c5e1033efb70c6f476fd/firmware/spacedrums_2_hub.ino)

## 1. 断开 USB，接好四根线

下表适用于支持 3.3 V 供电、I²C 上拉到 3.3 V 的模块。按开发板型号选一列，GPIO 数字看板边丝印。裸芯片需要转接板。

| MPU6050 模块 | 经典 ESP32 DevKit（WROOM-32） | ESP32-S3-DevKitC-1 | Seeed XIAO ESP32S3 |
| --- | --- | --- | --- |
| VCC | 3V3 | 3V3 | 3V3 |
| GND | GND | GND | GND |
| SDA | GPIO21 | GPIO8 | D4（GPIO5） |
| SCL | GPIO22 | GPIO9 | D5（GPIO6） |

GY-521 的 AD0 若板载下拉可空着，也可用第五根线接 GND，地址为 `0x68`。若已拉到 3V3，则地址为 `0x69`。固件会尝试两个地址。INT、XDA、XCL 留空。用短杜邦线，若模块缺少 I²C 上拉，SDA、SCL 各用一个 4.7 kΩ 电阻接到 3V3。其他开发板请按对应板型的 SDA/SCL 接线，程序使用 Arduino 板型定义的引脚。

## 2. 确定电脑地址，配置 Wi-Fi

ESP32 连接 2.4 GHz Wi-Fi。电脑连同一路由器，可以用 Wi-Fi 或网线，两个设备之间须能互访。在 Windows PowerShell 执行：

```powershell
ipconfig
cd E:\A_WorkSpace\heikesong\mpu6050-wifi-test
Copy-Item .\mpu6050_wifi\wifi_config.example.h .\mpu6050_wifi\wifi_config.h
notepad .\mpu6050_wifi\wifi_config.h
```

复制配置只需做一次。将 `WIFI_SSID` 和 `WIFI_PASSWORD` 填为自己的网络。将 `PC_IP` 填为电脑在这个局域网上的 IPv4。比如 WLAN 的 IPv4 为 `10.10.102.125`，就写 `const IPAddress PC_IP(10, 10, 102, 125);`。连不同网络后请重新查地址。若要先只测接线，可以暂时保留空 SSID，串口照常输出。

## 3. 先开电脑接收器，再给第一块板烧录

在上面的项目目录运行 `python receive.py`，保持窗口打开。Python 3 接收器仅依赖标准库，每块板每半秒显示一条读数；需要逐包显示时用 `python receive.py --all`。出现 Windows 防火墙提示时允许 Python 在当前可信任的专用网络接收数据。

**PlatformIO**：把第一块板用 USB 数据线接电脑，在第二个 PowerShell 窗口运行（以下以经典 ESP32 为例）：

```powershell
cd E:\A_WorkSpace\heikesong\mpu6050-wifi-test
pio device list
pio run -e esp32dev -t upload --upload-port COM5
pio device monitor --port COM5 --baud 115200
```

`COM5` 换成板子实际下载串口，可通过拔插对照。经典 ESP32 用 `esp32dev`，ESP32-S3-DevKitC-1 用 `s3devkit`（此配置用 USB-to-UART 口看串口），XIAO ESP32S3 用 `xiaos3`。再次烧录前先按 Ctrl+C 关闭串口监视器。

**Arduino IDE**：也可以安装 Espressif 的 `esp32` 开发板包，打开 `mpu6050_wifi/mpu6050_wifi.ino`，选择与实物一致的板型和端口并上传。用 XIAO S3 的原生 USB 看串口时打开 `USB CDC On Boot`。程序使用板包自带的 Wire、WiFi、WiFiUDP 库。

## 4. 怎么判断成功

1. 串口监视器调到 115200，打开后点一下板上的 EN / RESET。典型输出为 `I2C 0x68 WHO_AM_I=0x68`，随后开始打印采样。若 AD0 拉高，前一个值改为 `0x69`，WHO_AM_I 仍为 `0x68`。
2. 接入 Wi-Fi 后，串口显示 `Wi-Fi up` 和发送目标。电脑窗口应显示同一块板的 MAC、递增的 seq、开机毫秒数、`a[g]` 和 `gyro[deg/s]`。采样目标为 50 Hz，默认显示模式下相邻两行 seq 相差约 25 是正常的。
3. 模块平放时，加速度向量长度约 1 g，垂直桌面的轴接近 +1 或 −1 g，角速度接近 0 °/s。缓慢翻转 90° 并再次放稳，约 1 g 会换到另一根轴上；转动过程中角速度有响应，停下后回到接近零。
4. 测第二路时，第二块 ESP32 单独接自己的 MPU6050，烧同一份程序。电脑能看到两个 MAC，分别转动一块即可对应左右手。若手上只有一个模块，可断电后换板分次验证。只要两块 ESP32 都有供电，电脑收到的样本数据都走 Wi-Fi。

| 现象 | 优先检查 |
| --- | --- |
| 反复显示 `No ready MPU6050` | 板型与 SDA/SCL 是否对应、两端是否共地、VCC 是否有 3.3 V、排针是否焊牢。若串口还打印了其他 WHO_AM_I，核对模块芯片型号。 |
| 串口六轴正常，一直显示 `serial only` | 空 SSID 时填写配置并重新烧录。若提示重试 Wi-Fi，核对 SSID、密码和 2.4 GHz 网络。 |
| 串口显示 `UDP sent`，电脑无输出 | 核对串口中的目标 IP 是否等于电脑当前局域网 IPv4，启动接收器，检查 Windows 入站 UDP 4210 权限。校园网或访客 Wi-Fi 可能隔离终端，可用允许终端互访的 2.4 GHz 热点复测。 |
