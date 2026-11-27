# 电商主图三尺寸快速批量裁剪

面向服装电商的 Windows 批量裁剪工具。根据人物、服装分割结果和可见主体轮廓裁剪上衣、裤装和全身图，保留输入子目录结构。

| 比例 | 主图尺寸 |
| --- | --- |
| 1:1 | 2000 × 2000 |
| 3:4 | 1800 × 2400 |
| 2:3 | 2000 × 3000 |

## 开始使用

1. 安装 64 位 Python 3.11、3.12 或 3.13，推荐 3.12。
2. 双击 `01_install_all.bat` 创建虚拟环境、安装 CPU 依赖并下载模型。首次安装需要联网。模型下载后可离线裁剪。
3. 将图片或商品子文件夹放入 `input/`，再双击 `run_crop.bat`。结果位于 `output/`，运行详情见 `output/crop_log.csv`。
4. 如需处理单个文件夹，将其拖到 `run_single_folder.bat`，或双击该脚本选择目录。结果位于 `single_output/所选文件夹名称/`。

文件名或输入目录内的子文件夹名可用以下前缀指定类型。例 `input/商品A/sy_001.jpg`。

| 类型 | 前缀 |
| --- | --- |
| 上衣 | `sy`、`half_sy` |
| 裤装 | `kz`、`half_kz` |
| 全身 | `qs`、`full` |

## 可选设置

- 角标使用自己的透明 PNG，放在 `assets/corner_overlay.png`。启动裁剪时会询问是否叠加。
- 通过 `config.json` 调整留白、锐化、压缩质量和预览图。默认会把裁剪失败的原图移动到配置指定的失败目录。要让原图留在输入位置，将 `move_failed_originals` 设为 `false`。
- `03_check_environment.bat` 可检查依赖、模型和裁剪几何。

## 在 CMD 中单独下载模型

在项目根目录打开 Windows 命令提示符（CMD），运行：

```cmd
02_download_models.bat
```

已创建 `venv` 时，也可以用下面的命令直接下载，无需在结束时按键：

```cmd
venv\Scripts\python.exe scripts\download_models.py
```

两份模型合计约 336 MiB，下载到本地 `models/`。脚本会校验 MD5，并跳过已通过校验的文件。只检查已有模型时，在 Python 命令末尾加 `--check-only`。

## 许可证

项目源码采用 MIT 许可证，见 [LICENSE](LICENSE)。人物和服装分割模型由安装脚本从 [rembg 的上游发布页](https://github.com/danielgatis/rembg/releases/tag/v0.0.0) 下载。
