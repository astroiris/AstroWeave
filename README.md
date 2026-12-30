# AstroWeave

AstroWeave 将星图选目标、编排观测、相机试拍和设备控制放在同一套软件中。桌面和 `astrow` 终端共用观测地点、设备配置和拍摄计划。优先支持 Debian 系 Linux，另提供 Windows x64 版本。

**[下载首个正式版 1.0.0](https://github.com/astroiris/AstroWeave/releases/tag/v1.0.0)**　·　[图文手册](https://github.com/astroiris/AstroWeave/blob/v1.0.0/AstroWeave-使用手册.md)　·　[更新说明](https://github.com/astroiris/AstroWeave/blob/v1.0.0/docs/releases/1.0.0.md)

## Linux 安装

在下载目录执行以下命令。APT 会从当前系统的软件源获取依赖。首次运行前请核对版本号为 `AstroWeave 1.0.0`。

```sh
sudo apt install ./astroweave_1.0.0-1_all.deb
astrow --version
astrow -desk
```

Ubuntu 24.04 或 Zorin OS 18 x86_64 用户也可解压 `AstroWeave-1.0.0-linux-amd64.tar.gz`，运行 `安装AstroWeave.sh`。两种方式任选其一。相机驱动、PHD2 和扩展星表请按需安装。

## 从目标到拍摄计划

第一次使用可先离线试排。[图文指南](docs/观测列表.md)附有示例清单、坐标格式和终端命令。

1. 在「设置 → 观测地点」保存经纬度和海拔。也可以从已连接的赤道仪读取，核对后保存。
2. 在「星图」按类型和角尺寸挑选目标，点击「加入观测列表」，或打开「拍摄 → 拍摄计划序列 → 自动编排…」直接粘贴目标编号或输入坐标。
3. 先看「可拍推荐」和高度曲线。点「自动编排」生成预览，核对排除原因和预计时段后采用。点「检查设备」验证连接及参数，确认现场条件和图像保存设置后再执行。

![按目标高度、天光及可用窗口生成的拍摄计划](docs/images/自动编排预览.png)

**执行前请在现场核对天气、线缆、遮挡和机械限位。** 自动编排会避开上中天附近的时段，当前版本不执行子午线翻转。停止或异常退出后，请检查赤道仪是否实际停泊。

## Windows x64 安装

运行 `AstroWeave-1.0.0-windows-x64-setup.exe`，在 64 位 Windows 10（1809 或更新版本）或 Windows 11 上为当前用户安装。安装包内含 Python、Qt 和星图数据，可以离线安装，安装位置是 `%LOCALAPPDATA%\AstroWeave`。从开始菜单打开「AstroWeave」或「AstroWeave 终端」，两者使用相同的设备设置和观测计划。也可以从 PowerShell 调用终端入口。

```powershell
& "$env:LOCALAPPDATA\AstroWeave\astrow.exe" -h
& "$env:LOCALAPPDATA\AstroWeave\astrow.exe" -desk
```

Windows 程序已在 Wine 兼容环境中验证，原生系统与硬件还需实测。使用网络 INDI 时，在「设置 → 连接与启动」填写服务主机地址和端口。PHD2 可连接本机或远程事件服务器。本机安装 PHD2 后，可以在导星设置中指定程序路径。需要重新解算星点时，请另行配置可从 Windows 调用的 `solve-field` 和索引。带 WCS 的 FITS 可直接读取坐标。

### Windows 尼康 USB 直连（实验功能）

安装版与便携版均支持通过 Windows 便携设备服务（WPD）探测尼康相机。尚未用尼康 Z 6II 真机完成联调。便携版请将 `AstroWeave-1.0.0-windows-x64-portable.zip` 完整解压到有写入权限的文件夹，双击 `AstroWeave.exe`。保留 `AstroWeave.portable` 标记时，桌面和终端均使用解压目录中的 `AstroWeave.ini`，与旧版配置分开。

1. 关闭相机，使用支持数据传输的 USB 线直连电脑，再开机。关闭其他控机和照片导入程序。插入可写的存储卡，设为 M 档和单张拍摄，选择普通定时快门。参见[尼康 Z 6II 联机说明](https://onlinemanual.nikonimglib.com/z7II_z6II/en/11_connecting_to_computers_and_hdmi_devices_01.html)。
2. 在「设备 → 相机」点击「USB 检查」，或双击程序目录中的 `USB 检查.cmd`。单机检查会读取快门档位，不触发快门，不写入设备选择。若系统能看到 USB 机身但 WPD 未列出，请检查设备管理器里的「便携设备」和 Windows 媒体组件。
3. 点击「重新探测」，选择 `Nikon Z 6II [USB …]` 并连接。同型号多机按完整名称区分。只有成功读取快门和拍摄能力后才会显示「已连接」。可在「驱动参数」读取快门列表，在「拍摄 → 单张预览」选择档位试拍。
4. 拍摄会在相机卡内保留原件。建议选择单一 NEF 或 JPEG。开启「设置 → 文件与保存 → 保存单张预览」并指定目录后，软件会把图像另存到电脑。NEF 按传感器有效像素写入 FITS，JPEG 为机身处理后的彩色数据。停止等待或出现传输错误时先检查机身与卡中照片，软件不会自动补发 USB 快门指令。

直连仅支持机身公布的定时亮场档位，ISO 由机身设定。暂不支持 B 门、视频和制冷控制。其他设备仍可使用网络 INDI。详见[USB 接入说明](https://github.com/astroiris/AstroWeave/blob/v1.0.0/packaging/windows/usb-guide.txt)。

```powershell
.\astrow.exe doctor --camera
.\astrow.exe scan
.\astrow.exe connect camera "Nikon Z62"
.\astrow.exe properties camera
.\astrow.exe disconnect camera
```

在 Linux 上重新打包时，需安装 MinGW-w64 x86-64 的 GCC、G++ 和 binutils，以及 Python pip 和 Pillow。运行 `python3 scripts/build-windows.py --portable` 在 `dist/` 生成便携 ZIP。构建安装版还需 NSIS。运行 `python3 scripts/build-windows.py --both` 可从同一套文件生成安装版和便携版。

复测 Windows 包时，建议再用一台未预装 Visual C++ 运行库的电脑。把 ZIP 解压到源码目录外，在源码根目录用包内的 Python 运行下面的命令，路径按解压位置修改。检查会用临时配置启动终端，加载 USB 组件和 NEF 解码器并测试 Qt 离屏绘制，全程无需连接相机。

```powershell
& "D:\AstroWeave\runtime\python.exe" -X utf8 .\scripts\check-windows-runtime.py
```

## 终端操作

同一个 AstroWeave 安装包包含桌面和终端入口。两种界面共用设备、观测地点、输出设置、保存的计划和拍摄执行器。终端命令无需启动图形会话。一次设备操作执行期间，桌面和终端的其他设备指令会提示忙碌。

```sh
astrow
astrow -h
astrow -desk
astrow commands
astrow capture -h
```

直接运行 `astrow` 进入交互模式。在 `astrow>` 提示符后可输入 `scan`，也可粘贴完整的 `astrow scan`。行末加反斜杠可继续在下一行输入。`help` 与 `astrow -h` 显示同一份操作指南，`help capture` 查看拍摄参数。按 Tab 补全命令、选项、设备类型或文件路径。输入 `exit`、`quit` 或「退出」结束终端。Ctrl+C 请求停止当前操作，清理完成后可以继续操作或退出。桌面端右下角有「退出」按钮，也可按 Ctrl+Q。独立运行的命令也适合脚本调用，执行成功返回 0，执行失败返回非零，中途取消返回 130。

进入交互终端前会检查运行依赖、配置文件、设备操作占用、INDI 和已启用的 PHD2。可随时运行 `doctor` 重新检查，或在系统终端用 `astrow doctor --json` 获取结构化结果。在交互终端首次 `scan` 或 `connect` 时，若本机 INDI 尚未运行，会启动已经安装并启用的驱动。由交互终端启动的服务随会话正常退出而停止。单独运行 `astrow scan` 可读取已有本机或远程服务。

下面是在本机模拟一次观测的例子。先在一个终端运行前两条命令，再在另一个终端运行其余命令。模拟使用独立设置文件与 17624 端口，避免改写设备设置。首次启动需要安装 INDI 组件。

```sh
astrow --config simulation.ini server 127.0.0.1 17624
astrow --config simulation.ini indi --simulator

astrow --config simulation.ini scan
astrow --config simulation.ini connect camera "CCD Simulator"
astrow --config simulation.ini capture --exposure 2 --count 5 --output ./simulation-frames
```

使用 `astrow connect camera ASI715MC` 这样的命令可按当前扫描结果匹配相机型号。匹配多个设备时输入扫描结果中的完整名称。桌面端在设备页选择驱动返回的相机。传感器信息、曝光范围和拜耳排列由驱动或图像头提供。

Linux 上使用尼康相机时，可在「设置 → 驱动与组件」选择尼康驱动，或在已安装 `indi-gphoto` 的主机上运行 `astrow indi --driver nikon`。同一台相机只启动一份驱动。通用驱动可能只显示 `GPhoto CCD`。连接后，若 INDI 要求填写像元尺寸，打开「设备 → 相机 → 驱动参数 → 读取驱动参数 → 像元尺寸」，按机身规格以微米为单位填写后点击「应用到硬件」。矩形像元需要分开填写 X 和 Y。对于方形像元，终端可用 `astrow connect camera "设备名" --pixel-size 微米数`，将设备名和微米数换成实测设备信息。软件会读回核对，分辨率和位深由驱动在首张曝光时读取。Windows USB 直连无需这一步。

连接实际设备可使用已有远程 INDI 服务，或用 `astrow indi --driver zwo --driver onstep` 在本机运行已安装的驱动。省略驱动参数时使用桌面端保存的启用项。按坐标转向可用 `astrow goto --coords 05:35:17 -5.39 --hours`，可用 `--center` 或 `--no-center` 覆盖拍照居中的设置。指定观测地点后可用 `astrow plan M31 M42 --count 10 --save` 生成计划，再用 `astrow sequence run` 执行。还可用 `connect all` 连接已保存的 INDI 设备、`status --live` 查看连接、`properties camera` 查看驱动参数、`jog north` 点动赤道仪、`guide-connect` 连接 PHD2 设备、`sync 已解算.fits` 同步赤道仪坐标。使用 `solve` 解算图像、`polar` 读取三张已解算 FITS 计算极轴偏差、`autofocus` 自动对焦、`video` 录制 SER。

### 用终端选目标

下列命令只列出星表或预览队列。推荐按已保存的地点和当前时刻筛选，角尺寸的单位为角分。

```sh
astrow catalog
astrow plan
astrow plan --object-type nebula --min-size 60
astrow plan M31 M42 --hms 03:23:00 +70:00:00 --galactic 118 18 --altaz 45 90 --count 10 --exposure 180
astrow plan --targets-file targets.txt --min-alt 30 --twilight -12 --json
```

按需下载用 `astrow catalog download nebulae`、`astrow catalog download ic` 或 `astrow catalog download gaia`。在 `plan` 后加 `--save` 会替换当前共享计划。执行前建议先用 `astrow sequence run --dry-run --live` 做只读检查。`--targets-file` 接收的是[待排序的目标清单](docs/观测列表.md)，下面的指令文件则按写入顺序执行。

### 从 TXT 或 Word 执行拍摄计划

将计划保存为 UTF-8 TXT 或 Word DOCX，每个文本行、段落或表格行写一个步骤。以 `#` 开头的行是注释。用 `astrow sequence template` 查看模板，或者从下面的示例开始。拍摄的两个数字依次为曝光秒数和帧数。

```text
# AstroWeave 拍摄计划
转向 M42
切换滤镜 1
拍摄 60 10
等待 5
capture --exposure 120 --count 5 --frame LIGHT
```

```sh
astrow sequence check "计划.docx"
astrow sequence load "计划.docx"
astrow sequence run --output ./frames
```

`check` 预览步骤，`load` 把计划保存到桌面和终端共用的设置。`sequence run "计划.txt" --output ./frames` 可直接执行指定文件。程序先校验整个文件，再开始设备操作。TXT 和 DOCX 使用受支持的观测命令，可以在拍摄步骤指定 `--guided`，在此之前通过 `开始导星` 或 `guide` 步骤启动 PHD2。旧版 Word `.doc` 可另存为 `.docx`。现有 JSON 计划仍可导入和运行。桌面端「拍摄计划序列 → 导入计划…」将文件步骤追加到当前计划，核对后可以保存或执行。

### 预检与观测日志

```sh
astrow sequence check "拍摄计划.docx"
astrow sequence run "拍摄计划.docx" --dry-run --output ./frames
astrow sequence run "拍摄计划.docx" --dry-run --live --json --output ./frames
astrow sequence run "拍摄计划.docx" --output ./frames --log night.jsonl
astrow sequence report night.jsonl --json
```

`check` 预览计划及所需设备和曝光总量。`--dry-run` 展开定时任务，并检查本机设备配置、观测窗口、保存模板、输出路径、可用磁盘空间和所需解算器。再加 `--live` 只读取 INDI 与 PHD2 状态，并在驱动提供范围时核对曝光和滤镜槽位。预检不移动设备、不启动导星、不拍照也不创建输出目录。曝光合计只计计划帧，实际运行还需计入转向、读出、导星稳定、解算和重拍。

通过 `sequence show "拍摄计划.docx" > night.json` 可导出解析后的标准计划，用于复核或从脚本执行。`--log` 在指定的新文件逐行写入 JSON，记录计划及其 SHA-256、实际配置、UTC 时间、动作、图像路径、失败和取消。用 `sequence report` 查看最后进入的步骤与已保存文件数。日志支持在 SSH 终端用 `tail -f night.jsonl` 查看，遇到缺少结束记录的日志会显示「缺少结束记录」。

计划指定滤镜槽位时，软件在曝光前后核对滤镜轮回报。逐帧记录中的 `wheel_slot`、`wheel_filter` 和 `camera_filter` 分别表示开始曝光时轮子所在的槽位、驱动报告的滤镜名和相机 FITS 头中的滤镜名。两处名称不一致时会提示核对，保存的 FITS 保留相机原始信息。若在曝光期间检测到槽位改变，会标注已收到的图像，停止后续曝光。

预检与执行分离参考 Rubin 的任务图预览。设备预检参考 Las Cumbres Observatory 的提交前验证。终端日志参考 CASA 无图形执行时可指定日志路径的工作流。[Rubin LSST Science Pipelines](https://pipelines.lsst.io/v/d_2026_09_28/getting-started/singleframe.html#aside-collections-and-quantum-graphs) · [LCO 观测 API](https://developers.lco.global/#validate-a-requestgroup) · [CASA 命令行配置](https://casadocs.readthedocs.io/en/v6.7.3/api/casaconfig.html)

INDI 相机确认曝光完成后，若 FITS 损坏，程序会重拍该帧一次。Windows USB 直连不会自动重发快门指令。PHD2 反馈断开时，程序在设定的超时范围内尝试重连。重新稳定后才会开始下一张。连接或设备状态无法确认、连续收到坏帧、磁盘写入失败时，当前计划停止并返回原因。

## 设备驱动安装

Linux 安装包不捆绑设备驱动。安装后在 **设置 → 驱动与组件 → 下载驱动与组件** 选择相机品牌、设备协议或 PHD2。打开目录无需联网。点击「下载并安装」才刷新所选软件源，经系统授权后由 APT 安装所选包和依赖。Ubuntu 及其衍生系统还可显式选择添加上游 PPA，可用包取决于源、架构及系统版本。[INDI Ubuntu 软件源](https://indilib.org/download/ubuntu.html) · [PHD2 软件源](https://openphdguiding.org/downloads/)

图谱天文（ToupTek Astro）、ZWO 或 PHD2 还可以从 0.4.0 里程碑归档的完整包解压出驱动备份，校验通过后安装。

主页面显示可在本机运行的已安装组件，包括以前版本的专用驱动。相机按设备家族识别，实际支持型号由驱动版本及厂商 SDK 决定。许多基础协议由同一个 indi-bin 包提供，安装后分别列出，需要运行的驱动由用户勾选。系统已有组件会被识别，远程连接只需要远端服务器提供相应驱动。设备专用参数仍可在各设备的「驱动参数」页读取和设置。

Linux 接尼康单反或微单时，在驱动目录选择 Nikon（`indi_nikon_ccd`，由 `indi-gphoto` 提供）。如果选用通用 gPhoto，名称可能只有 `GPhoto CCD`。两种驱动请只启用一个，避免争用同一机身。换机或重新插线后，确认没有拍摄任务，再重启对应驱动并重新探测。终端识别 `Nikon Z62`、`Z6II` 和 `Nikon Z6_2`，实际命令仍使用驱动提供的原始设备名。

## 连接设备

1. 在本机或局域网启动 INDI 服务器和对应驱动。默认服务器为 `localhost:7624`，可在 **设置 → 连接与启动** 修改。打开 **设备 → 连接** 自动探测。按设备种类选择驱动，点「连接」或「连接已选设备」。若设备具有多种接口，会出现在相应类别的下拉框。
2. 导星使用 PHD2。进入 **设备 → 导星**，点击「启动 PHD2」。首次使用需要在 PHD2 的配置向导中指定导星相机和赤道仪，并启用「工具 → 启用服务器」。在 **设置 → 设备默认值 → 导星** 可读取配置列表、选择默认配置、设置远程地址、端口及程序路径。保存后回到导星页点「连接」。默认本机地址为 `localhost:4400`。
3. 没有实体设备时，可在 **设备 → 连接** 点击「启动本机模拟器」。此功能需要 `indi-bin`，会启动相机、赤道仪、滤镜轮、电调焦和场旋器模拟驱动。启动后仍可自行选择和连接；相机取图和序列可以走完正常流程。
4. 用于文件输出时，在 **设置 → 文件与保存** 选择目录、文件格式和命名模板。单张预览与序列可以分别开启保存。格式支持 FITS 和 TIFF，FITS 保留相机驱动返回的原始文件。旧版若选过 XISF，需要重新选择并保存格式。

设备页的连接状态来自最近一次探测或操作，点击「自动探测」可刷新。已断开的 INDI 设备需要在设备页重新连接，拍摄计划会在执行前检查所需设备。所有设备的别名与默认参数集中在 **设置 → 设备默认值**，也可从各设备右上角直达。手动操控区提供制冷、停泊、调焦、旋转和导星等指令。滤镜轮按驱动报告的槽位生成按钮，自定义名称优先显示。平场板按驱动能力提供开盖、合盖、开灯、关灯，使用 INDI 的 `CAP_PARK` 与 `FLAT_LIGHT_CONTROL` 属性。

导星页实时显示 PHD2 的运行状态、最近 120 帧的赤经与赤纬误差曲线、RMS 和信噪比，可开始或停止导星、循环曝光及抖动。导星曝光时长会在开始导星和循环曝光前传入 PHD2。误差单位取决于 PHD2 回报的像元比例，无有效比例时使用像素。设备配置和导星算法由 PHD2 管理。关闭 AstroWeave 后，PHD2 可继续独立运行。

在 **设备 → 导星**，待 PHD2 开始导星并稳定后点击「开启实时调参」。软件读取两轴现用算法，只试调算法公开的修正强度。使用固定导星曝光时，可勾选「同时试调导星相机的固定曝光」。PHD2 原生自动曝光可保持该选项关闭。日志显示试调、复测和回退。点击「结束实时调参」可结束本轮调节，PHD2 继续导星。拍摄计划接管导星时会先等待参数恢复。

**导星相机读出**显示驱动回报的 BIN、画幅、角秒/像素和子帧状态，并用连续有效导星帧的时间戳计算实测周期。使用 BIN2 时，在 PHD2 新建独立配置，连接相机后选择「高级设置 → 相机 → Binning → 2」，为该配置准备暗场并重新校准，再到 AstroWeave 的导星默认值选择此配置。使用 ZWO 原生驱动时，断开相机后可在相机属性选择 8-bit 或 16-bit。PHD2 2.6.14 的远程接口可读取 BIN，位深需在相机属性中确认。单星子帧能减少读出，多星导星需要关闭该选项。比较设置时可记录相近天况下的导星周期、角秒 RMS 和主相机星形。[PHD2 相机设置](https://openphdguiding.org/man/Advanced_settings.htm) · [ZWO 驱动属性](https://github.com/OpenPHDGuiding/phd2/blob/v2.6.14/src/cam_zwo.cpp#L106-L181)

## 赤道仪手动控制

星图选中目标后可勾选「GoTo 后自动居中」。连接赤道仪和主相机后，软件转向、拍摄测试帧，并用本地 Astrometry.net 解算画面中心。超出容差时修正指向并重新拍摄核验。默认测试曝光 3 秒、容差 1 角分，最多修正 3 次。索引沿用「拍摄 → 图像解算」的目录。在「设置 → 设备默认值 → 赤道仪 → GoTo 自动居中」可调整参数并为拍摄计划启用。计划在居中成功后才开始下一步，解算失败或修正耗尽时会停止并记录原因。

在星图点击「按坐标 GoTo…」，选择赤道系（ICRS、FK5 J2000、FK5 当日或 FK4 B1950）、质心平黄道系（J2000 或当日）或银道系。赤经可选小时或角度，其他经纬度使用角度，支持十进制与冒号分隔的六十进制。核对换算后的 ICRS 坐标，点击「选为 GoTo 目标」可先在星图检查，再点击 GoTo。坐标目标默认拍照复核并居中，独立开关位于「设置 → 设备默认值 → 赤道仪 → GoTo 自动居中」；星图勾选框可覆盖本次选择。

「设置 → 外观」提供石墨蓝、松林绿、暗红三种配色，选择后即时生效并记住。应用菜单、窗口及侧栏使用同一份 AstroWeave 图标。

面板显示 INDI 赤道仪实际报告的 RA、Dec 脉冲导星倍率。0.4.0 里程碑备份中的 OnStep 驱动以只读方式报告倍率。在赤道仪上更改倍率后，应在 PHD2 重新校准。[OnStep 驱动](https://github.com/indilib/indi/blob/v2.1.6/drivers/telescope/lx200_OnStep.cpp) · [PHD2 校准](https://openphdguiding.org/man/Basic_use.htm)

在 **设备 → 赤道仪** 点按方向键可微调赤道仪，每次移动约半秒。停泊中或正在导星时禁用方向键。当地恒星时与平太阳时按观测经度计算，优先使用设置中保存的经度。赤经、赤纬默认读取驱动，在单张预览解算成功后显示图像中心的 ICRS 坐标。拍摄新图或移动赤道仪后恢复显示驱动坐标。在单张预览完成解算后，点击「同步赤道仪坐标」可将图像中心写入赤道仪，并查看驱动回报的坐标。

## 拍摄与星图

- **单张预览**可调整曝光、帧类型、增益、偏置、像素合并和滤镜。点击拍摄后显示相机回传的图像、直方图和像素统计。曝光可切换 µs、ms、s，再拖动滑块或直接输入。增益支持滑块与数值输入，两项范围由驱动提供。自动识别彩色 RAW 的 Bayer 排列并生成 RGB 预览，保存保留原始像素。驱动没有提供增益或偏置属性时，可以选择「跟随驱动」。
- **设备 → 电调焦 → 自动对焦**连接拍摄相机与支持绝对位置的 INDI 电调焦后即可使用。选择初始步长和曝光时间，点击「自动对焦」。每次采样显示预览、位置、有效星数与全场 FWHM 中值（当前合并倍率下的像素）。使用线性图像拟合椭圆高斯 PSF，筛除饱和、边缘和形状异常的星点。控制器先测得焦点两侧，再逐步缩小步长并复拍两次确认。若驱动已启用有效空程补偿，使用驱动的补偿；否则从同一方向接近，并在曲线侧翼反向复测、估计空程。星点过少会复拍，无法验证焦点会尝试返回起始位置。停止按钮立即请求结束本次操作。面板参数本次直接生效。测量和同向消隙的参考见 [Ekos 对焦手册](https://kstars-docs.kde.org/en/user_manual/ekos-focus.html)。
- **自动编排**可从单张预览、拍摄计划序列或星图进入。编号、ICRS 赤经赤纬、银道、黄道及高度方位可混合使用，每次最多 32 个目标。高度方位按加入时刻锁定天区。默认选未来 24 小时内的当前或下一个夜晚，以 60 秒间距计算高度，避开上中天前后约 10 分钟。可选滚动 6、12、24 小时及三种暮光条件。每组按 LIGHT 拍摄，预留转向、滤镜、居中、对焦、导星和读出时间。过期或变更地点后重新编排。
- **计划中的间隔自动对焦**默认在累计完成约 60 分钟的科学曝光后、下一张开始前对焦，累计时间可以跨目标。长曝光整张拍完才对焦，最后一张拍完后结束观测。对焦使用下一批素材的滤镜和像素合并，启用 PHD2 的计划会在对焦期间暂停导星，复拍前重新稳定。算法沿用全场星点 FWHM 测量。计划预留对焦时间，对焦失败会停止序列。在生成计划时可改「累计曝光对焦」，也可用 `astrow plan M42 --refocus-minutes 60`。没有电调焦可设为 0。步长和对焦时间在「设置 → 设备默认值 → 电调焦 → 自动对焦」设置。
- **自动导星**在计划目标转向前停导，到位后启动 PHD2 并等待稳定。拍摄前需取得连续三帧有效且达标的反馈。丢星、超差或反馈中断后，还需连续达标至「设备默认值 → 导星 → 最短稳定时间」。等待超时会停止计划。PHD2 已确认抖动稳定时不会重复计时。饱和但仍有位置反馈的星点仅用于判断误差，饱和帧不参与自动调参。启用「按反馈调节曝光与 RA / Dec 修正强度」后，每十二帧评估一次。多个时间窗持续出现同向欠修正或交替过修正，且实际导星脉冲与之相符时，每次只试调一个轴三个百分点。低信噪比时可将计划设置的固定导星曝光提高一档。调节后复测误差与信噪比，效果不佳会回退。结束时恢复仍由本次调节持有的参数，并保留用户在 PHD2 中作出的新选择。[PHD2 导星算法](https://openphdguiding.org/man/Guide_algorithms.htm)
- **单帧导星提醒**覆盖从准备拍摄到相机交付图像的时段，其中包含读出。出现提醒时请查看星形再决定是否保留。图像交付后在本机生成预览或写盘时发生的异常，不会追记到上一张。INDI 确认坏图后允许的一次补拍会重新等待导星稳定，单独判断新图的质量。
- **从试拍加入计划**可在单张预览点击「加入拍摄计划」，核对帧数后加入队列。序列支持复制步骤，底部显示设备连接数。执行中点击底部计划进度可从星图或其他页面返回序列。
- **拍摄计划序列**可添加、重排、编辑并保存步骤。可执行 GoTo、解除停泊、停泊、相机制冷、停止制冷、切换滤镜、电调焦移动、场旋器旋转、PHD2 导星、等待与批量曝光。曝光批次可分别设置帧数、帧间延时和抖动间隔。设备拒绝命令时，日志记录停在的步骤。计划在结束停泊前异常中断时，日志会提示停泊尚未确认。按目标生成的序列可自动对焦。子午线翻转仍由用户或架台控制。
- **图像解算**可打开 FITS、TIFF、PNG、JPEG 或使用最近一张相机图像。已有 FITS WCS 可以直接用于位置读数，也可以点击「解算图像」重新求解和导出带 WCS 的 FITS。Astrometry.net 在本机运行。默认索引适合较宽的视场，窄视场可在页面中指定含相应 `index-*.fits` 的目录。[Astrometry.net 索引说明](https://data.astrometry.net/)
- **像素读数**在预览区右下角显示，像素位置从左上角 `(0, 0)` 开始。RGB 图像显示原始通道值，黑白图像显示灰度。Bayer 帧中带星号的通道用附近像素估算。有 WCS 时会同时显示赤经、赤纬及角秒／像素。
- **极轴校准**需要在设置中保存观测地点。使用拍摄参数连续取三张星野照片，每次取样之间由用户只转动赤经轴，建议间隔约 20–30°，保持赤纬和相机安装方向固定。也可导入这一过程记录的三张带 WCS 和观测时间的 FITS。程序按曝光时间修正地球自转，计算高度、方位和总极轴偏差。
- **视频拍摄**支持通过可录制的 INDI 相机驱动保存 SER。可设定单帧曝光、录制时长并提前结束。可在实时预览中调节曝光和增益，或直接开始录制。录制期间继续显示实时画面，视频单帧曝光上限由驱动提供。远程 INDI 会将文件保存到服务器上的指定绝对路径。[INDI 视频流与记录属性](https://docs.indilib.org/drivers/standard-properties/index.html#ccd-streaming)
- **设置**可选择预览拉伸和直方图的计数模式，查看保存目录剩余空间，并设置观测地点。启用后星图会显示所选目标当时的高度角和方位角。
- **星图**可叠加天赤道、J2000 黄道和银道面，内置 HIP、Messier、常用深空对象及 OpenNGC 的 8,372 条有坐标的 NGC 记录。点「扩展星表」按需下载星云与星团、IC、Gaia DR3 亮星（G ≤ 8）。星图可按类型和角尺寸筛选。加入观测列表只收集目标，点 GoTo 才会转向。实际限位由现场和赤道仪驱动管理。
- 文件名模板可使用 `{date}`、`{time}`、`{target}`、`{frame}`、`{filter}`、`{exposure}`、`{gain}`、`{offset}`、`{binning}`、`{index}`。

设备发现和连接流程参考 [N.I.N.A. 连接设备](https://nighttime-imaging.eu/docs/develop/site/quickstart/equipment.html)和 [KStars Ekos 设备配置](https://kstars-docs.kde.org/en/user_manual/ekos-profile-editor.html)。拍摄界面和流程参考 [N.I.N.A. 拍摄面板](https://nighttime-imaging.eu/docs/develop/site/tabs/imaging.html)和 [N.I.N.A. 高级序列](https://nighttime-imaging.eu/docs/develop/site/sequencer/advanced/advanced.html)。设备对接参考 [INDI 标准属性](https://docs.indilib.org/drivers/standard-properties/index.html)和 [PHD2 事件与接口](https://github.com/OpenPHDGuiding/phd2/wiki/EventMonitoring)。目标排序和队列的交互参考 [Ekos 调度器](https://kstars-docs.kde.org/en/user_manual/ekos-scheduler.html)、[Ekos 拍摄](https://kstars-docs.kde.org/en/user_manual/ekos-capture.html)与 [N.I.N.A. 序列](https://nighttime-imaging.eu/docs/master/site/sequencer/simple/simple/)。离线星表来自 Stellarium 与 OpenNGC，许可和署名见[第三方资料](https://github.com/astroiris/AstroWeave/blob/v1.0.0/packaging/debian/copyright)。

## 真实巡天影像

星图页的 **真实巡天** 标签可下载所选目标附近的 DSS2 Red 归档实拍 FITS，显示数据来源与观测日期。影像保留 WCS，点击影像会转换为 ICRS 天球坐标，可用于左侧 GoTo。图像下载和解码在后台运行，缓存保留最近 8 个视场，下载失败时会显示原因。DSS 数据来源和使用说明见 [STScI DSS](https://archive.stsci.edu/cgi-bin/dss_form)及[数据使用说明](https://archive.stsci.edu/publishing/data-use)。

## 运行和安装

使用系统 Python 从源码运行，或在 Debian 系 Linux 打包后安装。

```sh
/usr/bin/python3 -m astroweave
./scripts/build-deb.sh
/usr/bin/python3 scripts/build-install-bundle.py
sudo apt install ./dist/astroweave_1.0.0-1_all.deb
```

APT 显示 `1:1.0.0-1`。前缀 `1:` 沿用此前的 Debian 版本纪元，末尾 `-1` 为打包修订号。应用显示 `1.0.0`。历史标签 `v0.4.0` 的部分文件也带有旧构建号 `1.0.0`，请按 GitHub 的 `v1.0.0` 标签下载。

相机驱动、SDK 与传感器资料见[相机参考资料](docs/cameras.md)。

## 虚拟观测测试

可运行 `/usr/bin/python3 scripts/check-observing-list.py --nights 36` 离线检查各地的时间窗口和设备动作顺序。用 `/usr/bin/python3 scripts/soak-observing-list.py /tmp/astroweave-list` 可经本机回环模拟设备完成一次短队列。可选 `--overnight` 是为北半球冬夜设计的 32 张 × 900 秒实时时长测试，需要适合的季节和约 9 小时，不满足窗口条件时会中止。

在装好运行依赖和 pytest 的源码目录运行以下命令。长流程只连接临时回环端口，在输出目录新建独立配置和图像，不使用真实设备或已有观测计划。

```sh
QT_QPA_PLATFORM=offscreen /usr/bin/python3 -m pytest -q
/usr/bin/python3 scripts/soak-virtual-night.py /tmp/astroweave-check
```

默认加速模拟曝光和导星事件，覆盖 22 小时的计划积分量。加上 `--speed 1` 可按实际曝光时长运行。默认验证源码，添加 `--cli /usr/bin/astrow` 或 `--cli .\AstroWeave\astrow.exe` 可改测指定的安装包程序。结果保存在新建的 `virtual-*` 目录中，包含运行日志、进程资源记录、FITS 图像和通过校验后生成的 `summary.json`。摘要中的 `focus_after_frames` 和 `dither_after_frames` 列出每次对焦、抖动之前已经保存的总帧数，包含开头的 4 张传输检查图。两张 90 分钟的曝光应当在第 17 和第 18 张图像保存后才分别触发对焦。

在安装了 INDI 模拟器的 Linux 上，可以用以下命令进行 20 分钟的并发压测。程序会启动独立的模拟相机和滤镜轮，持续拍摄并回读 FITS，同时从 12 路连接反复扫描设备。建议预留 1 GB 磁盘空间。

```sh
/usr/bin/python3 scripts/stress-observation.py /tmp/astroweave-check --seconds 1200 --workers 12
```

默认探测窗口为 0.3 秒。加上 `--scan-seconds 1.2` 可按常规扫描时间复测。压测时相机下载超时默认跟随软件初始设置（30 秒），可加 `--camera-timeout 3` 模拟更短的等待时限。配置仅作用于本轮模拟，不影响用户设备。`scan_attempts` 是扫描总次数，等于窗口内收齐设备的次数 `scans` 加上失败次数 `scan_errors`。若短窗口内未收齐设备，压测会沿用同一条连接继续等待。迟到的回复记入 `late_scans`，同时保留在 `scan_errors` 中，便于区分响应较慢和一直未发现设备。

每轮在单独的 `obs-*` 目录保存结果。完成后查看 `summary.json` 内的批次错误、扫描失败次数和图像数量。程序会逐张比较接收与保存的像素，`checksums.missing_cards` 表示原图没有提供完整的校验字段。观测进程异常退出时，独立的管理进程会关闭模拟服务，并在缺少完整结果时写入 `interrupted.json`。其中的文件数只表示磁盘上的文件数量。

本次正式版的覆盖范围与限制见[发布验证记录](https://github.com/astroiris/AstroWeave/blob/v1.0.0/docs/releases/1.0.0-validation.md)。
