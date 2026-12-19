# 天文相机传感器与驱动备份

本页列出参考资料与厂商链接。曲线原图、驱动和 SDK 仅在本地归档，未随源码上传。

收集日期为 2026 年 11 月 16 日。覆盖深空、行星、太阳及导星相机中的代表性传感器。曲线按相机型号保存，可以离线查看。黑白传感器和带 Bayer 阵列的彩色传感器分别保留原图。

## 传感器与曲线

QE 表示不同波长的入射光子被转换成电子的比例。相对响应图即使用百分比标注，也可能只是把最高响应归一到 100%。查阅时以原图的纵轴、测试说明和相机型号为准。厂商公布的单个峰值不能用来把归一化曲线换算成经过校准的绝对 QE。曲线原图和手册图均保留厂商署名与来源，供项目参考。

| 传感器 | 代表相机与用途 | 本地曲线 | 原始来源 |
| --- | --- | --- | --- |
| Sony IMX571 | ASI2600MM/MC Pro、QHY268M/C、图谱天文 ATR2600M，APS-C 深空 | MM QE · MC 相对响应 · QHY268 厂商绝对响应 | [ZWO](https://www.zwoastro.com/product/asi2600/) · [QHYCCD](https://www.qhyccd.com/astronomical-camera-qhy268/) · [ToupTek](https://www.touptek-astro.com/dso-cooled-cameras/ATR2600M/) |
| Sony IMX455 | ASI6200MM/MC Pro、QHY600，36 × 24 mm 深空 | MM QE · MC 相对响应 | [ZWO](https://www.zwoastro.com/product/asi6200/) · [QHYCCD 规格](https://www.qhyccd.com/specifications-comparison/) |
| Sony IMX410 | ASI2400MC Pro，36 × 24 mm 彩色深空 | MC 相对灵敏度 | [ZWO](https://www.zwoastro.com/product/asi2400mc-pro/) |
| Sony IMX411 | QHY411，科学成像 | QHY411 标注 Absolute Response 的曲线 | [QHYCCD](https://www.qhyccd.com/scientific-camera-qhy411-qhy461/) |
| Sony IMX533 | ASI533MM/MC Pro、QHY533M/C，方形深空 | MM QE · MC 相对响应 | [ZWO 手册](https://i.zwoastro.com/wp-content/uploads/2024/07/9f26af0bec5c60ea84107dfec8314859.pdf) · [QHYCCD 规格](https://www.qhyccd.com/specifications-comparison/) |
| Sony IMX585 | ASI585MM/MC Pro、ASI585MM/MC Air、Player One Uranus Pro，行星及深空 | Pro MM QE · Pro MC QE · Air MM 相对响应 · Air MC 相对响应 | [ZWO Pro 手册](https://i.zwoastro.com/wp-content/uploads/2025/09/04a912015d682f11887ca758deedb947.pdf) · [ZWO Air](https://www.zwoastro.com/product/asi585air/) · [Player One](https://player-one-astronomy.com/download/Product%20specification%20manual/Uranus-M%20Pro%20camera%20Munual.pdf) |
| Sony IMX294 | ASI294MC Pro，4/3 英寸彩色深空 | MC 相对响应 | [ZWO](https://www.zwoastro.com/product/asi294/) |
| Sony IMX492 | ASI294MM Pro、QHY294M Pro，4/3 英寸黑白深空 | ASI294MM Pro 相对输出比较图 | [ZWO](https://www.zwoastro.com/product/asi294/) · [QHYCCD 规格](https://www.qhyccd.com/specifications-comparison/) |
| Sony IMX183 | ASI183MM/MC Pro、QHY183M/C，小像元深空 | MM 相对响应 · MC 相对响应 | [ZWO](https://www.zwoastro.com/product/asi183/) · [QHYCCD 规格](https://www.qhyccd.com/specifications-comparison/) |
| Sony IMX174 | ASI174MM，太阳和行星 | 黑白 QE | [ZWO](https://www.zwoastro.com/product/asi174mm/) |
| Sony IMX432 | Player One Apollo-M MAX Pro，太阳成像 | 黑白相对响应 | [Player One](https://www.player-one-astronomy.com/product/apollo-m-max-pro-usb3-0-mono-camera-imx432/) |
| Sony IMX462 | ASI462MM、QHY5III462M/C，行星及近红外 | ASI462MM QE · ASI462MM 相对响应 | [ZWO](https://www.zwoastro.com/product/asi462mm/) · [QHYCCD](https://www.qhyccd.com/planetary-camera-qhy5iii462c/) |
| Sony IMX678 | ASI678MC，行星 | 彩色 QE | [ZWO 手册](https://i.zwoastro.com/zwo-website/manuals/ASI678_Manual_EN_V1.0.pdf) |
| Sony IMX290 | ASI290MM Mini，导星 | 黑白 QE | [ZWO 导星对比](https://www.zwoastro.com/2023/03/14/the-differences-between-asi220mm-mini-and-asi290mm-mini/) |
| SmartSens SC2210 | ASI220MM Mini，导星 | 黑白 QE | [ZWO 导星对比](https://www.zwoastro.com/2023/03/14/the-differences-between-asi220mm-mini-and-asi290mm-mini/) |

## 相机驱动备份

厂商安装程序和 SDK 存放在 `drivers/` 下，原样保存。Windows 原生驱动、ASCOM、DirectShow 和 SDK 对应不同的接入方式。Linux 集成可从厂商 SDK 开始。备份文件未安装或执行，且独立于 AstroWeave 的安装包。文件级来源记录下载地址，SHA-256 清单可用于检查本地备份是否完整。

| 厂商 | 已保存的 Windows 文件 | 已保存的 Linux 文件 | 厂商入口 |
| --- | --- | --- | --- |
| ZWO | 原生驱动 3.29.0.0 · ASCOM x64 6.5.37 · 跨平台 SDK 1.42 | SDK 归档内含 Linux/macOS 子包 | [Windows 驱动](https://www.zwoastro.com/software_v1/) · [SDK](https://www.zwoastro.com/software/product-sdk/) |
| QHYCCD | 相机原生驱动 · Windows x64 SDK 26.07.28 | Linux x86-64 SDK · Linux ARM64 SDK | [驱动及 AllInOne](https://www.qhyccd.com/download/) · [SDK 日志](https://www.qhyccd.com/html/prepub/log_en.html#!log_en.md) |
| Player One | 原生驱动 1.6.4.28 · ASCOM 6.5.10.1 · Windows SDK 3.10.1 | Linux SDK 3.10.1 | [Player One 下载中心](https://www.player-one-astronomy.com/service/software/) |
| 图谱天文（ToupTek Astro） | 设备与 ASCOM 驱动 · DirectShow · 原生 x64 · 原生 x86 | 跨平台 SDK 20260908，包含 Linux 子目录 | [图谱天文下载中心](https://www.touptek-astro.com.cn/downloads/) |

ZWO 下载页面和实际交付的版本存在差异，本索引使用下载文件的名称和 SDK 内层归档的版本。超过下载时限的 QHYCCD AllInOne 未保存，本地备份含其独立相机驱动和 SDK。SVBONY 下载页对对应文件设有访问限制，保留其 [官方驱动和 SDK 入口](https://www.svbony.com/downloads/software-driver)。
