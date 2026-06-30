#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
仅导出“运动补偿后”3D框对应的2D投影 JSON（不做可视化）。

输出格式对齐 cr_baidu_json.py：
- categories
- images
- annotations
- calibrations
- is_labeled_3d
- total_frames
"""

import argparse
import copy
import glob
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Set, Tuple

import cr_baidu_json_12_13 as base


# 强制相机时间戳提前 50ms（单位：微秒）后再与 LiDAR 时间戳求差
CAM_TS_FORCE_SHIFT_US = 50000


def _to_float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return default


def _get_loc_xyz(obj: dict) -> Tuple[float, float, float]:
    loc = obj.get("location", {})
    if not isinstance(loc, dict):
        return 0.0, 0.0, 0.0
    return (
        _to_float(loc.get("x", 0.0)),
        _to_float(loc.get("y", 0.0)),
        _to_float(loc.get("z", 0.0)),
    )


def _get_vel_xyz(obj: dict) -> Tuple[float, float, float]:
    vel = obj.get("velocity", {})
    if not isinstance(vel, dict):
        return 0.0, 0.0, 0.0
    # 兼容 velocity={vx,vy,vz} 与 velocity={x,y,z} 两种命名
    vx = _to_float(vel.get("vx", vel.get("x", 0.0)))
    vy = _to_float(vel.get("vy", vel.get("y", 0.0)))
    vz = _to_float(vel.get("vz", vel.get("z", 0.0)))
    return vx, vy, vz


def compensate_objs_by_location_velocity(objs3d: list, dt_s: float) -> list:
    """用 location + velocity * dt 计算目标在相机时刻的新位置。"""
    if abs(dt_s) < 1e-12:
        return objs3d

    out = []
    for obj in objs3d:
        x, y, z = _get_loc_xyz(obj)
        vx, vy, vz = _get_vel_xyz(obj)
        obj_new = copy.deepcopy(obj)
        loc = obj_new.get("location")
        if not isinstance(loc, dict):
            loc = {}
            obj_new["location"] = loc
        loc["x"] = x + vx * dt_s
        loc["y"] = y + vy * dt_s
        loc["z"] = z + vz * dt_s
        out.append(obj_new)
    return out


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--roots", nargs="+", required=True)
    ap.add_argument("--info_json", default="")
    ap.add_argument("--cam_map_json", default="")
    ap.add_argument("--out_json", required=True, help="输出 JSON 路径")
    ap.add_argument("--process_cam_dirs", nargs="*", default=["cam12", "cam13"])
    ap.add_argument("--async_cam_dirs", nargs="*", default=["cam12", "cam13"])
    ap.add_argument("--max_async_dt_s", type=float, default=0.05, help="超过阈值直接跳过该图片")
    ap.add_argument("--dt_scale", type=float, default=1.0, help="补偿时对时间差的缩放系数（默认1.0）")
    ap.add_argument("--workers", type=int, default=1, help="并行处理图片的线程数")
    return ap.parse_args()


def process_one_motion_image(
    img_path: str,
    cam_dir: str,
    cam_blob: dict,
    objs3d: list,
    lid_ts: str,
    root: str,
    ts: str,
    async_cam_dirs: Set[str],
    max_async_dt_s: float,
    dt_scale: float,
):
    dt_s = 0.0
    if cam_dir in async_cam_dirs:
        img_ts = base.parse_timestamp_us_from_stem(os.path.splitext(os.path.basename(img_path))[0])
        lidar_ts = base.parse_timestamp_us_from_stem(lid_ts)
        if img_ts is None or lidar_ts is None:
            return None
        img_ts_shifted = img_ts - CAM_TS_FORCE_SHIFT_US
        raw_dt_s = (img_ts_shifted - lidar_ts) / 1e6
        if abs(raw_dt_s) > max_async_dt_s:
            return None
        dt_s = raw_dt_s * dt_scale

    objs_comp = compensate_objs_by_location_velocity(objs3d, dt_s)
    anns_comp, cats_comp = base.process_one_cam_for_image(
        img_path=img_path,
        objs3d=objs_comp,
        cam_blob=cam_blob,
        motion_dt_s=0.0,
        ego_vel_lidar=None,
        velocity_mode="relative",
        debug_cfg=None,
    )

    if not anns_comp:
        return None

    calib_blob = {
        "K": cam_blob["K"],
        "D": cam_blob["D"],
        "P": cam_blob["P"],
        "width": cam_blob["width"],
        "height": cam_blob["height"],
        "camera": cam_blob["name"],
        "cam_dir": cam_dir,
        "root": root,
        "ts": ts,
        "lidar_ts": lid_ts,
        "camera_type": cam_blob["type"],
    }
    return img_path, anns_comp, calib_blob, cats_comp


def main():
    args = parse_args()

    cam_map = None
    if args.cam_map_json:
        cam_map = base.read_json(args.cam_map_json)
        if not isinstance(cam_map, dict):
            raise ValueError("--cam_map_json 内容必须是 dict")

    process_cam_dirs: Set[str] = set(args.process_cam_dirs or [])
    async_cam_dirs: Set[str] = set(args.async_cam_dirs or [])

    out = {
        "categories": set(),
        "images": [],
        "annotations": [],
        "calibrations": [],
        "is_labeled_3d": [],
        "total_frames": 0,
    }

    tasks = []
    for root in args.roots:
        if not os.path.isdir(root):
            print(f"[WARN] root 不存在，跳过: {root}")
            continue
        print(f"[INFO] 处理 root: {root}")

        parsed_data_dir = os.path.join(root, "parsed_data")
        output_dir = os.path.join(root, "output")
        info_path = base.find_info_json_for_root(root, args.info_json if args.info_json else None)
        if not info_path:
            print(f"[WARN] 未找到 calib/info json: {root}")
            continue
        info = base.load_info_json(info_path)
        sensor_lut = base.build_sensor_lookup(info)
        ts_list = base.discover_timestamps(parsed_data_dir)

        for ts in ts_list:
            frames_dir_ts = os.path.join(parsed_data_dir, ts, "frames")
            lidar_dir = os.path.join(output_dir, ts, "3D_OD", "lidar")
            if not os.path.isdir(frames_dir_ts) or not os.path.isdir(lidar_dir):
                continue

            for lidar_json in sorted(glob.glob(os.path.join(lidar_dir, "*.json"))):
                data = base.read_sense3d(lidar_json)
                if data is None:
                    continue
                lid_ts = os.path.splitext(os.path.basename(lidar_json))[0]
                cam_root = os.path.join(frames_dir_ts, lid_ts, "images")
                if not os.path.isdir(cam_root):
                    continue

                cam_dirs = sorted([d for d in os.listdir(cam_root) if os.path.isdir(os.path.join(cam_root, d))])
                if process_cam_dirs:
                    cam_dirs = [d for d in cam_dirs if d in process_cam_dirs]
                if not cam_dirs:
                    continue

                cam_dir_to_sensor = base.resolve_cam_mapping(cam_dirs, info, cam_map)
                camblob_cache = {}
                for cam_dir, sensor_name in cam_dir_to_sensor.items():
                    sensor = sensor_lut.get(sensor_name)
                    if sensor is None:
                        continue
                    blob = base.make_camera_blob(sensor)
                    blob["cam_dir"] = cam_dir
                    camblob_cache[cam_dir] = blob

                objs3d = data["3d_od"]["annotations"]
                for cam_dir, cam_blob in camblob_cache.items():
                    img_dir = os.path.join(cam_root, cam_dir)
                    img_files = sorted(
                        [f for f in os.listdir(img_dir) if f.lower().endswith((".jpg", ".jpeg", ".png", ".bmp"))]
                    )
                    for fn in img_files:
                        tasks.append((
                            os.path.join(img_dir, fn),
                            cam_dir,
                            cam_blob,
                            objs3d,
                            lid_ts,
                            root,
                            ts,
                            async_cam_dirs,
                            args.max_async_dt_s,
                            args.dt_scale,
                        ))

    workers = max(1, int(args.workers or 1))
    if workers == 1:
        results = [process_one_motion_image(*task) for task in tasks]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(lambda task: process_one_motion_image(*task), tasks))

    for item in results:
        if item is None:
            continue
        img_path, anns_comp, calib_blob, cats_comp = item
        out["images"].append(img_path)
        out["annotations"].append(anns_comp)
        out["calibrations"].append(calib_blob)
        out["is_labeled_3d"].append(True)
        out["total_frames"] += 1
        for c in cats_comp:
            out["categories"].add(c)

    out["categories"] = sorted(out["categories"])
    base.write_json(out, args.out_json)
    print(f"[OK] 完成")
    print(f"  total_frames: {out['total_frames']}")
    print(f"  out_json: {args.out_json}")


if __name__ == "__main__":
    main()
