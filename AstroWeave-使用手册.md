# AstroWeave 使用手册与版本档案

AstroWeave 0.6.0 是用于连接天文设备、控制拍摄和运行观测计划的开发预览版。桌面和 `astrow` 终端共用设备设置、观测地点、输出目录和保存的拍摄计划。以下界面截图来自 Linux 0.6.0，使用 INDI 模拟设备与合成星场。

## 安装和启动

源码仓库不含安装包。可在 [GitHub Releases](https://github.com/astroiris/AstroWeave/releases) 查看已上传的附件，或在 Linux 下运行 `bash scripts/build-deb.sh` 生成本地安装包。下文的文件名对应各版本的构建产物。

**Linux x86_64**。当前包在 Ubuntu 24.04 / Zorin OS 18 环境构建。在项目目录安装 `.deb`，然后从应用菜单打开 **AstroWeave**，或运行 `astrow -desk`。图形安装包也可解压后运行 `安装AstroWeave.sh`。 `astroweave_0.6.0_all.deb` · `AstroWeave-0.6.0-ubuntu24.04-amd64.tar.gz`

```sh
sudo apt install ./dist/astroweave_0.6.0_all.deb
astrow -desk
```

**Windows x64**。将 `.exe` 拷贝到 Windows 10（1809 或更新版本）或 Windows 11 后运行。从开始菜单打开 **AstroWeave** 或 **AstroWeave 终端**。Windows 版通过网络连接 INDI 服务，PHD2 和本地图像解算器按需另行配置。原生 Windows 和真实设备待实测。 `AstroWeave-0.6.0-windows-x64-setup.exe`

## 第一次观测

### 连接设备并设置保存位置

1. 本机连接设备时，在 **设置 → 驱动与组件** 选择需要的驱动。设备连接到另一台电脑时，在 **设置 → 连接与启动** 填写那台电脑的 INDI 地址和端口，默认端口是 `7624`。
2. 打开 **设备 → 连接**，点 **自动探测**，在各设备的下拉框选实际驱动回报的名称，再点 **连接** 或 **连接已选设备**。在 Linux 上可以点击 **启动本机模拟器** 体验流程，需先安装 `indi-bin`。
3. 在 **设置 → 文件与保存** 选择输出目录和 FITS 或 TIFF 格式，分别配置单张预览与序列是否保存。在 **设置 → 观测地点** 保存经纬度，供计划排程和极轴校准使用。

![设备连接页，模拟相机、赤道仪、场旋器和电调焦已连接](docs/images/设备连接.png)

使用导星时，先在 PHD2 的配置向导连接导星相机和赤道仪，在 **工具** 中启用服务器。返回 **设备 → 导星** 连接 PHD2，默认端口是 `4400`。设备别名和默认参数集中在 **设置 → 设备默认值**。

### 星图选目标并试拍

1. 打开 **星图**，搜索 `M42`、`NGC` 编号或目标名称。点 **用于拍摄** 可填入目标。通过 **按坐标 GoTo…** 也可以选择赤道、黄道或银道坐标系，输入坐标并核对换算结果。
2. 赤道仪已连接并解除停泊时，点 **GoTo 赤道仪**。如勾选 **GoTo 后自动居中**，需连接主相机，并配置 `solve-field` 和匹配视场的索引。软件会试拍、解算并复拍确认。星图上的色线可在 **设置 → 星图显示** 分别开关。

![星图搜索 M42，可在左侧选择拍摄目标或执行 GoTo](docs/images/星图与GoTo.png)

3. 在 **拍摄 → 单张预览** 选择曝光、增益、像素合并和帧类型，点 **拍摄**。画面下方显示直方图和统计。移动鼠标可查看像素读数，有 WCS 的图像还可查看天球坐标。试拍参数合适后，可点 **加入拍摄计划**。

![单张预览中的合成星场、直方图和像素统计](docs/images/单张预览.png)

### 编排并运行拍摄计划

1. 打开 **拍摄 → 拍摄计划序列**。可手动添加步骤，导入 TXT、DOCX 或 JSON，也可点 **按目标生成计划…** 让软件依据观测地点、目标高度和可见时段排程。
2. 核对曝光、帧数、滤镜、导星和结束停泊。按目标生成的计划默认累计约 60 分钟科学曝光后，在当前帧完成且还有下一帧要拍时自动对焦。没有电调焦时，可在生成计划时把累计曝光对焦设为 `0`。
3. 点 **执行计划**，从下方日志查看进度和错误。点 **停止** 可请求结束，停止后查看日志确认最后一步和赤道仪停泊状态。下图是模拟合演里保存的示例计划，实际观测需按当晚地点和时段重新生成。

![拍摄计划序列展示 M42 拍摄批次、按累计曝光对焦和结束停泊](docs/images/拍摄计划序列.png)

## 终端速查

在系统终端输入 `astrow` 进入交互模式。它会先做启动自检。看到 `astrow>` 后可输入 `scan`、`help` 或 `help capture`，用 Tab 补全，输入 `exit` 退出。从系统终端直接调用时使用 `astrow -h` 查看帮助。

在 Linux 上用独立配置跑一次模拟试拍。先在第一个终端运行前两行，保留模拟服务；在第二个终端运行余下命令。两边从同一目录运行。

```sh
astrow --config simulation.ini server 127.0.0.1 17624
astrow --config simulation.ini indi --simulator

astrow --config simulation.ini doctor
astrow --config simulation.ini scan
astrow --config simulation.ini connect camera "CCD Simulator"
astrow --config simulation.ini capture --exposure 2 --count 3 --output ./simulation-frames
```

执行 TXT 或 DOCX 计划时，每行或每个段落写一个步骤，例如 `拍摄 2 3` 表示拍摄 3 张、每张 2 秒。使用这三条命令查看模板、校验计划、检查已连接的设备和输出目录。确认后可用 `astrow sequence run "计划.txt" --output ./night-frames --log night.jsonl` 正式执行。若使用模拟配置，在每条命令的 `astrow` 后加 `--config simulation.ini`。

```sh
astrow sequence template
astrow sequence check "计划.txt"
astrow sequence run "计划.txt" --dry-run --live --output ./night-frames
```

## 开发版本与发布说明

六个里程碑按开发顺序编号。GitHub Release 以对应的 `v0.x.0` 作为标签并标记为预发行。`1.0.0` 留给首次正式发布，目前尚无正式版。历史归档保留原构建标识和校验值，当前安装包已按 `0.6.0` 重新构建。

| 版本 | 里程碑 | 构建与测试 | GitHub Release 文案 |
| --- | --- | --- | --- |
| 0.1.0 | I.R.I.S. 天文后期工作台 | `astroweave-iris-0.6.1.tar.gz` | [v0.1.0](docs/releases/0.1.0.md) |
| 0.2.0 | 转向设备控制与独立星图 | `astroweave_0.7.0_all.deb` | [v0.2.0](docs/releases/0.2.0.md) |
| 0.3.0 | INDI 设备接入与拍摄工具 | `astroweave_0.16.0_all.deb` | [v0.3.0](docs/releases/0.3.0.md) |
| 0.4.0 | 多坐标系 GoTo、解算居中与自动化观测 | `AstroWeave-1.0.0-ubuntu24.04-amd64.tar.gz` | [v0.4.0](docs/releases/0.4.0.md) |
| 0.5.0 | `astrow` 终端与模拟观测压测 | `astroweave_1.2.0_all.deb` · [20 分钟压测报告](archive/testing/1.2.0-stress/测试报告.md) | [v0.5.0](docs/releases/0.5.0.md) |
| 0.6.0 | 当前开发预览。拍摄计划、观测自检与 Windows 安装包 | `astroweave_0.6.0_all.deb` · `AstroWeave-0.6.0-ubuntu24.04-amd64.tar.gz` · `AstroWeave-0.6.0-windows-x64-setup.exe` · [合演报告](archive/testing/1.5.1-rehearsal/合演报告.md) | [v0.6.0](docs/releases/0.6.0.md) |

从 0.4.0 里程碑的完整包恢复旧驱动时，先解压完整包。在当前 Linux 版的 **设置 → 驱动与组件 → 下载驱动与组件** 中选对应设备，再选 **从已解压的驱动备份安装**。程序核对包校验值后交给 APT。 `终端演示.mp4` · [项目 README](README.md)
