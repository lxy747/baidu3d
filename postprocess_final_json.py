#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""对已生成的 new_f2.json 做后处理，补产 l2 与 cam13 JSON。

用法:
  python postprocess_final_json.py new_baidu_train_new_class_xxx_new_f2.json --config pipeline_config.json
  python postprocess_final_json.py new_baidu_train_new_class_xxx_new_f2.json --skip_l2
"""

import argparse
import copy
import json
import os
import sys

import run_all1 as pipeline


def parse_args(argv):
    ap = argparse.ArgumentParser(
        description="复用 Step2b/Step6，对已有 final new_f2.json 补产 l2/cam13 结果。"
    )
    ap.add_argument(
        "input_json",
        nargs="?",
        default="",
        help="已生成的 new_f2.json。兼容旧用法：如果这里传 pipeline_config.json，则按配置寻找 final_json。",
    )
    ap.add_argument(
        "--config",
        default="pipeline_config.json",
        help="pipeline 配置路径。准确生成 l2 需要它提供 data_root 和 Step2b 参数。",
    )
    ap.add_argument(
        "--data_root",
        default="",
        help="覆盖 config 内的 data_root。",
    )
    ap.add_argument(
        "--step2_l2_json",
        default="",
        help="Step2b 中间 JSON 输出路径。默认使用 /tmp/{batch_id}/step2_l2.json",
    )
    ap.add_argument(
        "--final_json",
        default="",
        help="兼容旧参数：显式指定已生成的 new_f2.json 路径。",
    )
    ap.add_argument(
        "--out_l2_json",
        default="",
        help="显式指定 l2 输出路径。默认根据 config 或 final_json 文件名推导。",
    )
    ap.add_argument(
        "--out_cam13_json",
        default="",
        help="显式指定 cam13 输出路径。默认根据 config 或 final_json 文件名推导。",
    )
    ap.add_argument(
        "--cam13_images_dir",
        default="",
        help="显式指定 cam13 图像输出目录。默认根据 config，缺省为 final_json 同目录下 images_cam13。",
    )
    ap.add_argument(
        "--skip_l2",
        action="store_true",
        help="跳过 final_json_l2 生成",
    )
    ap.add_argument(
        "--skip_cam13",
        action="store_true",
        help="跳过 final_json_cam13 与 cam13 图像生成",
    )
    return ap.parse_args(argv)


def is_pipeline_config(path):
    if not path or not os.path.isfile(path):
        return False
    try:
        data = read_json(path)
    except Exception:
        return False
    return isinstance(data, dict) and "data_root" in data and "output" in data


def infer_l2_path(final_json):
    base, ext = os.path.splitext(final_json)
    if base.endswith("_new_f2"):
        return base + "_l2" + ext
    return base + "_l2" + ext


def infer_cam13_path(final_json):
    base, ext = os.path.splitext(final_json)
    if base.endswith("_new_f2"):
        return base + "_cam13" + ext
    return base + "_cam13" + ext


def load_pipeline_paths(args):
    legacy_final = args.final_json
    positional = args.input_json or ""

    # 旧用法: python postprocess_final_json.py pipeline_config.json --final_json xxx
    if positional and is_pipeline_config(positional):
        config_path = positional
        data_root_arg = args.data_root
        final_json = legacy_final
    else:
        config_path = args.config
        data_root_arg = args.data_root
        final_json = legacy_final or positional

    cfg = pipeline.load_cfg(config_path) if os.path.isfile(config_path) else {}

    if cfg and "data_root" in cfg and "output" in cfg:
        p = pipeline.resolve_paths(cfg, config_path, data_root_arg)
    else:
        final_abs = os.path.abspath(final_json) if final_json else ""
        p = {
            "py": "python",
            "batch_id": "",
            "data_root": "",
            "work_dir": os.path.join("/tmp", "postprocess_final_json"),
            "dir_list": os.path.join("/tmp", "postprocess_final_json", "dir_list.txt"),
            "json_step2_l2": os.path.join("/tmp", "postprocess_final_json", "step2_l2.json"),
            "json_final": final_abs,
            "json_final_l2": infer_l2_path(final_abs) if final_abs else "",
            "json_final_cam13": infer_cam13_path(final_abs) if final_abs else "",
            "cam13_img_dir": os.path.join(os.path.dirname(final_abs), "images_cam13") if final_abs else "",
            "motion_comp_enabled": True,
            "process_cam_dirs": ["cam12", "cam13"],
            "async_cam_dirs": ["cam12", "cam13"],
            "max_async_dt_s": 0.09,
            "dt_scale": 1.0,
            "cam13_enabled": True,
            "cam13_keep_cam_keyword": "cam0",
            "cam13_yaw_deg": 0.0,
            "cam13_pitch_deg": 5.0,
            "cam13_roll_deg": 0.0,
            "cam13_cx_offset": 0.0,
            "cam13_cy_offset": 0.0,
            "cam13_focal_scale": 1.0,
            "cam_map": "",
            "info_json": "",
            "workers": max(1, os.cpu_count() or 1),
        }

    if final_json:
        p["json_final"] = os.path.abspath(final_json)
    if args.step2_l2_json:
        p["json_step2_l2"] = os.path.abspath(args.step2_l2_json)
    if args.out_l2_json:
        p["json_final_l2"] = os.path.abspath(args.out_l2_json)
    elif final_json and (not cfg or not is_pipeline_config(positional)):
        p["json_final_l2"] = infer_l2_path(os.path.abspath(final_json))
    if args.out_cam13_json:
        p["json_final_cam13"] = os.path.abspath(args.out_cam13_json)
    elif final_json and (not cfg or not is_pipeline_config(positional)):
        p["json_final_cam13"] = infer_cam13_path(os.path.abspath(final_json))
    if args.cam13_images_dir:
        p["cam13_img_dir"] = os.path.abspath(args.cam13_images_dir)

    p["_has_pipeline_data"] = bool(p.get("data_root")) and os.path.isdir(p.get("data_root", ""))
    return p


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(data, path):
    out_dir = os.path.dirname(path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def ensure_final_json_exists(p):
    if not os.path.isfile(p["json_final"]):
        final_dir = os.path.dirname(p["json_final"]) or "."
        candidates = []
        if os.path.isdir(final_dir):
            candidates = sorted(
                name
                for name in os.listdir(final_dir)
                if name.endswith(".json") and "new_f2" in name
            )[:20]
        hint = ""
        if candidates:
            hint = "\n        当前输出目录下找到这些 new_f2 候选文件:\n        " + "\n        ".join(candidates)
        sys.exit(
            "[ERROR] 未找到已生成的未补偿 final JSON:\n"
            f"        {p['json_final']}\n"
            "        请先运行主流程生成 new_f2.json，或检查 pipeline_config.json 的 output 配置。\n"
            "        如果文件在其他位置，可用 --final_json /path/to/new_f2.json 显式指定。"
            f"{hint}"
        )


def ensure_roots(p):
    if not p.get("data_root") or not os.path.isdir(p["data_root"]):
        sys.exit(
            "[ERROR] 准确生成 l2 需要原始 data_root，用于重跑 Step2b。\n"
            "        仅输入 final_json 时没有原始 LiDAR 框和外参，无法严格重算 cam12/cam13 几何。\n"
            "        请增加 --config pipeline_config.json，或用 --skip_l2 只生成 cam13。"
        )
    os.makedirs(p["work_dir"], exist_ok=True)
    if not os.path.isfile(p["dir_list"]):
        print("========== Step 1: 扫描 clip 目录 ==========")
        pipeline.run(
            [
                p["py"],
                str(pipeline.ROOT / "step_1" / "get_pth_txt.py"),
                "--root",
                p["data_root"],
                "--out",
                p["dir_list"],
                "--sort",
            ]
        )
    return pipeline.read_roots(p["dir_list"])


def normalize_path_key(path):
    return os.path.normcase(os.path.normpath(str(path).replace("\\", "/")))


def get_frame_cam_dir(data, idx):
    cals = data.get("calibrations") or []
    if idx < len(cals) and isinstance(cals[idx], dict):
        cam_dir = cals[idx].get("cam_dir")
        if cam_dir:
            return str(cam_dir)
    img_path = str((data.get("images") or [""])[idx]).replace("\\", "/").lower()
    for cam_dir in ("cam12", "cam13"):
        if f"/{cam_dir}/" in img_path or f"_{cam_dir}_" in img_path:
            return cam_dir
    return ""


def ann_key(ann):
    if not isinstance(ann, dict):
        return None
    track_id = ann.get("track_id")
    if track_id not in (None, "", "NA"):
        return ("track_id", str(track_id))
    return None


def ann_xyz(ann):
    if not isinstance(ann, dict):
        return None
    xyz = ann.get("xyz")
    if isinstance(xyz, list) and len(xyz) >= 3:
        try:
            return tuple(float(v) for v in xyz[:3])
        except Exception:
            return None
    return None


def build_ann_lookup(anns):
    lookup = {}
    ordered = []
    for idx, ann in enumerate(anns or []):
        ordered.append((idx, ann))
        key = ann_key(ann)
        if key is not None and key not in lookup:
            lookup[key] = (idx, ann)
    return lookup, ordered


def squared_dist(a, b):
    return sum((float(x) - float(y)) ** 2 for x, y in zip(a, b))


def pick_l2_ann(ann, l2_lookup, l2_ordered, used_l2_indices, order_cursor):
    key = ann_key(ann)
    if key is not None:
        hit = l2_lookup.get(key)
        if hit is not None and hit[0] not in used_l2_indices:
            used_l2_indices.add(hit[0])
            return hit[1], order_cursor

    xyz = ann_xyz(ann)
    if xyz is not None:
        best = None
        best_d2 = None
        for idx, cand in l2_ordered:
            if idx in used_l2_indices:
                continue
            cand_xyz = ann_xyz(cand)
            if cand_xyz is None:
                continue
            d2 = squared_dist(xyz, cand_xyz)
            if best_d2 is None or d2 < best_d2:
                best = (idx, cand)
                best_d2 = d2
        # 10m 阈值足够覆盖 0.09s 内高速目标的位移，同时避免远距离误配。
        if best is not None and best_d2 is not None and best_d2 <= 100.0:
            used_l2_indices.add(best[0])
            return best[1], order_cursor

    while order_cursor < len(l2_ordered):
        idx, cand = l2_ordered[order_cursor]
        order_cursor += 1
        if idx not in used_l2_indices:
            used_l2_indices.add(idx)
            return cand, order_cursor

    return None, order_cursor


GEOMETRY_FIELDS = (
    "corners2d",
    "corners_cam",
    "bbox2d",
    "xyz",
    "whl",
    "theta",
    "alpha",
    "rot_cam_quat",
    "velocity",
    "global_velocity",
)


def merge_l2_geometry(final_data, step2_l2_data, process_cam_dirs):
    process_cam_dirs = set(process_cam_dirs or ["cam12", "cam13"])
    l2_by_image = {
        normalize_path_key(img): idx
        for idx, img in enumerate(step2_l2_data.get("images", []))
    }

    out = copy.deepcopy(final_data)
    images = out.get("images", [])
    annotations = out.get("annotations", [])
    l2_annotations = step2_l2_data.get("annotations", [])

    stats = {
        "frames_total": len(images),
        "frames_target": 0,
        "frames_l2_found": 0,
        "anns_total_target": 0,
        "anns_updated": 0,
        "anns_unmatched": 0,
    }

    for idx, img in enumerate(images):
        cam_dir = get_frame_cam_dir(out, idx)
        if cam_dir not in process_cam_dirs:
            continue
        stats["frames_target"] += 1
        if idx >= len(annotations):
            continue

        l2_idx = l2_by_image.get(normalize_path_key(img))
        if l2_idx is None or l2_idx >= len(l2_annotations):
            anns = annotations[idx] if isinstance(annotations[idx], list) else []
            stats["anns_unmatched"] += len(anns)
            continue

        stats["frames_l2_found"] += 1
        l2_lookup, l2_ordered = build_ann_lookup(l2_annotations[l2_idx])
        used_l2_indices = set()
        order_cursor = 0
        new_anns = []
        for ann in annotations[idx] or []:
            if not isinstance(ann, dict):
                new_anns.append(ann)
                continue
            stats["anns_total_target"] += 1
            l2_ann, order_cursor = pick_l2_ann(
                ann,
                l2_lookup,
                l2_ordered,
                used_l2_indices,
                order_cursor,
            )
            if not isinstance(l2_ann, dict):
                stats["anns_unmatched"] += 1
                new_anns.append(ann)
                continue

            ann_new = copy.deepcopy(ann)
            for field in GEOMETRY_FIELDS:
                if field in l2_ann:
                    ann_new[field] = copy.deepcopy(l2_ann[field])
            new_anns.append(ann_new)
            stats["anns_updated"] += 1

        annotations[idx] = new_anns

    out["annotations"] = annotations
    return out, stats


def run_l2_postprocess(p):
    if not p["motion_comp_enabled"]:
        print("[SKIP] Step2b 运动补偿已关闭 (step2.motion_comp.enabled=false)")
        return

    roots = ensure_roots(p)

    print("========== Step 2b: cam12/13 时间运动补偿 JSON ==========")
    pipeline.run_step2_motion_comp(p, roots)

    if not os.path.isfile(p["json_step2_l2"]):
        sys.exit(f"[ERROR] Step2b 输出不存在: {p['json_step2_l2']}")

    print("========== 合并: 保留 new_f2 的 XML 更新结果，仅替换 cam12/13 几何字段 ==========")
    final_data = read_json(p["json_final"])
    step2_l2_data = read_json(p["json_step2_l2"])
    out, stats = merge_l2_geometry(final_data, step2_l2_data, p["process_cam_dirs"])
    write_json(out, p["json_final_l2"])
    print(f"[OK] out_json={p['json_final_l2']}")
    print(
        "[STATS] "
        f"target_frames={stats['frames_target']} "
        f"l2_found={stats['frames_l2_found']} "
        f"anns_updated={stats['anns_updated']} "
        f"anns_unmatched={stats['anns_unmatched']}"
    )


def run_cam13_postprocess(p):
    print("========== Step 6: cam0->cam13 几何 remap ==========")
    pipeline.run_step6_cam13(p)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)

    p = load_pipeline_paths(args)

    ensure_final_json_exists(p)

    print(f"批次          : {p['batch_id']}")
    print(f"输入数据      : {p['data_root']}")
    print(f"未补偿 JSON   : {p['json_final']}")
    if not args.skip_l2:
        print(f"运动补偿 JSON : {p['json_final_l2']}")
    if not args.skip_cam13:
        print(f"cam13 JSON    : {p['json_final_cam13']}")
        print(f"cam13 图像    : {p['cam13_img_dir']}")
    print()

    if not args.skip_l2:
        run_l2_postprocess(p)

    if not args.skip_cam13:
        run_cam13_postprocess(p)

    print()
    print("========== 完成 ==========")
    if not args.skip_l2:
        print(f"运动补偿 JSON : {p['json_final_l2']}")
    if not args.skip_cam13:
        print(f"cam13 JSON    : {p['json_final_cam13']}")
        print(f"cam13 图像    : {p['cam13_img_dir']}")


if __name__ == "__main__":
    main()
