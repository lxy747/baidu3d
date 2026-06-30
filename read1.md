# 百度 3D 数据流水线

## 流程概览

| 步骤 | 脚本 | 作用 |
|------|------|------|
| 1 | `step_1/get_pth_txt.py` | 扫描 `data_root` 下 clip 子目录 |
| 2a | `step_2/cr_baidu_json.py` | 3D 框投影到各相机 2D（**未补偿**，全相机） |
| 2b | `code/build_motion_comp_json.py` | cam12/cam13 **时间运动补偿** JSON |
| 3 | `step_3/cp_img.py` | 基于 step2.json 拷贝图片为 `camX_文件名.jpg` |
| 4 | 外部 VPT 脚本 | 生成 XML（**只跑 1 次**，Step5 两分支共用） |
| 5a | `step_5/data_update_class.py` | 未补偿 JSON + XML → `new_f2.json` |
| 5b | `step_5/data_update_class.py` | 运动补偿 JSON + 同一 XML → `new_f2_l2.json` |
| 6 | `code/cr_cam13_img_json.py` | 对 `new_f2.json` 做 cam0→cam13 remap → `new_f2_cam13.json` |

```
Step1 → Step2a + Step2b → Step3 → Step4(VPT, 1次) → Step5a + Step5b(共用xml) → Step6
```

## 最终产物（3 个 JSON）

| 文件 | 含义 |
|------|------|
| `new_baidu_train_new_class_{batch}_new_f2.json` | 未补偿，全相机，XML 匹配后 |
| `new_baidu_train_new_class_{batch}_new_f2_l2.json` | cam12/13 时间运动补偿，XML 匹配后 |
| `new_baidu_train_new_class_{batch}_new_f2_cam13.json` | 由未补偿 JSON 经 cam0→cam13 几何变换 |

cam13 图像目录：`{output.root}/images_cam13_{batch}/`

## 快速使用

**1. 修改 `pipeline_config.json`（每批次改 `data_root`）：**

**2. 运行：**

```bash
cd /xyli/lxy/baidu_data_pipline
python run_all.py
python run_all.py pipeline_config.json
```

建议用 tmux 后台跑：`tmux new -s pipeline` → 运行 → `Ctrl+b d` 脱离。

**只对已生成的 `new_f2.json` 补产 l2/cam13：**

```bash
python postprocess_final_json.py pipeline_config.json
```

说明：`new_f2_cam13.json` 直接基于已生成的 `new_f2.json` 做 Step6；`new_f2_l2.json` 会先重跑 Step2b 得到 cam12/cam13 的补偿版几何结果，然后回填到已做过 XML 更新的 `new_f2.json` 中。类别、过滤结果等 XML 后处理字段保持不变，只替换 cam12/cam13 的 3D/2D 几何字段。如果只补 cam13：

如果 `new_f2.json` 不在 `output.root/final_json` 拼出的默认路径，可显式指定：

```bash
python postprocess_final_json.py pipeline_config.json --final_json /path/to/new_baidu_train_new_class_260324_13_new_f2.json
```

```bash
python postprocess_final_json.py pipeline_config.json --skip_l2
```

## 中间与输出结构

工作目录（跑完自动清理）：`/tmp/{batch_id}/`

```
/tmp/{batch_id}/
├── dir_list.txt
├── step2.json          # Step2a 未补偿
├── step2_l2.json       # Step2b 运动补偿
├── images_flat/        # Step3
└── xml/                # Step4（Step5a/5b 共用）
```

最终输出：`{output.root}/`

```
{output.root}/
├── new_baidu_train_new_class_{batch}_new_f2.json
├── new_baidu_train_new_class_{batch}_new_f2_l2.json
├── new_baidu_train_new_class_{batch}_new_f2_cam13.json
└── images_cam13_{batch}/          # Step6 图像
```

## 配置说明

| 字段 | 说明 |
|------|------|
| **data_root** | 批次目录（含多个 clip 子目录） |
| output.root | 最终 JSON 与 cam13 图像输出根目录 |
| output.final_json / final_json_l2 / final_json_cam13 | 输出文件名模板，`{batch_id}` 自动替换 |
| output.cam13_images_dir | cam13 图像目录名模板 |
| step2.motion_comp.enabled | 是否生成运动补偿 l2 JSON |
| step2.motion_comp.process_cam_dirs | 处理的相机目录，默认 cam12 cam13 |
| step2.motion_comp.async_cam_dirs | 做时间差补偿的相机 |
| step2.motion_comp.max_async_dt_s | 时间差超过阈值则跳过该图，默认 0.09s |
| step2.motion_comp.dt_scale | 补偿时间缩放系数 |
| step6_cam13.enabled | 是否生成 cam13 JSON |
| step6_cam13.pitch_deg 等 | cam0→cam13 虚拟视角参数 |
| tools.cam_map_json | `cam0` → `front_wide` 等相机映射 |
| tools.vpt_script | VPT 脚本路径 |
| tools.info_json_override | 强制指定标定模板（留空则按每个 clip 名称中的月日自动选） |
| options.cpus / gpus / workers | 并行资源 |
| options.iou_min | Step5 XML 匹配阈值 |
| options.require_xml_match | `true` 时未匹配 XML 的框丢弃 |
| options.force_step4 | `true` 强制重跑 VPT |
| python | Python 解释器 |

## 标定模板

| clip 月日 | 模板 |
|----------|------|
| 12-10 之前 | `step_2/new_calib_template.json` |
| 12-10 及之后 | `step_2/new_calib_template_1210.json` |

从每个 clip 目录名解析 `_YYYY_MM_DD_`，比较时只使用月日，不使用年份。

## 并行说明

| 步骤 | 并行方式 |
|------|----------|
| Step 2a | `--workers` 多线程投影 |
| Step 2b | 单线程（`build_motion_comp_json.py`） |
| Step 3 | `--workers` 多线程拷图 |
| Step 4 | 多 GPU 分片并行 VPT |
| Step 5 / 6 | 单线程 |

Step 4 仅处理尚无 XML 的图片；XML 已齐全时自动跳过。

## 前置条件

```bash
pip install opencv-python numpy scipy
```

`code/build_motion_comp_json.py` 依赖同目录下的 `cr_baidu_json_12_13.py`（`run_all.py` 会自动设置 `PYTHONPATH`）。
