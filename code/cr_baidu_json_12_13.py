#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量根目录 + 多相机 的 3D→2D 数据集构建脚本（对齐可视化脚本版本）
- 多线程加速：并行处理每张图片（每个 cam_dir 下的图片）
- 逻辑不变：输出顺序保持与原单线程版本一致
"""

import argparse, os, json, glob, copy, re
import numpy as np
import cv2
from typing import Dict, List, Optional, Set, Tuple
from scipy.spatial.transform import Rotation as R
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
CALIB_MONTH_DAY_CUTOFF = (12, 10)
CALIB_BEFORE = os.path.join(ROOT_DIR, "step_2", "new_calib_template.json")
CALIB_AFTER = os.path.join(ROOT_DIR, "step_2", "new_calib_template_1210.json")


# ========= 工具函数 =========
def _flatten_list_once(v):
    """扁平化一层嵌套列表，如果输入是 [[...]] 则返回 [...]"""
    if isinstance(v, list) and len(v) == 1 and isinstance(v[0], list):
        return v[0]
    return v


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(data, path):
    out_dir = os.path.dirname(path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def normalize_angle(x: float) -> float:
    x = (x + np.pi) % (2 * np.pi) - np.pi
    return float(x)


def inverse_r_t(r: R, t: np.ndarray):
    """与可视化脚本保持一致：计算相机到激光雷达的外参逆变换"""
    rotation_matrix = r.as_matrix()
    translation_vector = t.reshape((3, 1))
    external_matrix = np.hstack((rotation_matrix, translation_vector))
    external_matrix = np.vstack((external_matrix, np.array([0, 0, 0, 1]).reshape((1, 4))))
    inverse_matrix = np.linalg.inv(external_matrix)
    inv_t = inverse_matrix[:3, 3]
    inv_r = R.from_matrix(inverse_matrix[:3, :3])
    return inv_r, inv_t


def make_camera_blob(sensor: dict) -> dict:
    intr = sensor["intrinsic"]
    K = intr["K"]
    D = intr.get("D", [])
    W, H = int(sensor["width"]), int(sensor["height"])

    P = [
        [K[0][0], 0, K[0][2], 0],
        [0, K[1][1], K[1][2], 0],
        [0, 0, 1, 0]
    ]

    return {
        "name": sensor["name"],
        "type": sensor.get("type", "pinhole_camera"),  # ⭐ 关键
        "K": K,
        "D": D,
        "P": sum(P, []),
        "width": W,
        "height": H,
        "extrinsic": sensor["extrinsic"]["to_lidar_main"]
    }


def read_sense3d(path):
    try:
        d = read_json(path)
        _ = d["3d_od"]["frame_timestamp"]
        _ = d["3d_od"]["lidar_pose"]
        _ = d["3d_od"]["annotations"]
        return d
    except Exception as e:
        print(f"[WARN] 跳过无效 3D 文件: {path} ({e})")
        return None


def parse_timestamp_us_from_stem(stem: str) -> Optional[int]:
    """
    从文件名 stem 中提取时间戳（us）。
    优先使用纯数字；否则提取最长连续数字串。
    """
    if stem.isdigit():
        return int(stem)
    matches = re.findall(r"\d+", stem)
    if not matches:
        return None
    longest = max(matches, key=len)
    return int(longest) if longest else None


def maybe_compensate_obj_by_velocity(obj: dict, dt_s: float) -> dict:
    """
    用 LiDAR 坐标系下速度做线性位移补偿：
    p_img_time = p_lidar_time + v * dt
    """
    if abs(dt_s) < 1e-9:
        return obj

    vel = obj.get("velocity", {})
    loc = obj.get("location", {})
    if not isinstance(vel, dict) or not isinstance(loc, dict):
        return obj

    vx = float(vel.get("vx", 0.0))
    vy = float(vel.get("vy", 0.0))
    vz = float(vel.get("vz", 0.0))

    new_obj = copy.deepcopy(obj)
    new_obj["location"]["x"] = float(loc.get("x", 0.0)) + vx * dt_s
    new_obj["location"]["y"] = float(loc.get("y", 0.0)) + vy * dt_s
    new_obj["location"]["z"] = float(loc.get("z", 0.0)) + vz * dt_s
    return new_obj


def compensate_obj_position_by_velocity(
    obj: dict,
    dt_s: float,
    ego_vel_lidar: Optional[np.ndarray],
    velocity_mode: str,
) -> dict:
    """
    按速度模式做线性补偿：
    - relative: p' = p + v_obj * dt（v_obj 已是相对速度）
    - absolute: p' = p + (v_obj - v_ego) * dt（v_obj 为绝对速度）
    """
    if abs(dt_s) < 1e-9:
        return obj

    if velocity_mode == "relative" or ego_vel_lidar is None:
        return maybe_compensate_obj_by_velocity(obj, dt_s)

    vel = obj.get("velocity", {})
    loc = obj.get("location", {})
    if not isinstance(vel, dict) or not isinstance(loc, dict):
        return obj

    vx = float(vel.get("vx", 0.0)) - float(ego_vel_lidar[0])
    vy = float(vel.get("vy", 0.0)) - float(ego_vel_lidar[1])
    vz = float(vel.get("vz", 0.0)) - float(ego_vel_lidar[2])

    new_obj = copy.deepcopy(obj)
    new_obj["location"]["x"] = float(loc.get("x", 0.0)) + vx * dt_s
    new_obj["location"]["y"] = float(loc.get("y", 0.0)) + vy * dt_s
    new_obj["location"]["z"] = float(loc.get("z", 0.0)) + vz * dt_s
    return new_obj


def maybe_print_motion_debug(
    obj_raw: dict,
    obj_new: dict,
    dt_s: float,
    img_path: str,
    cam_blob: dict,
    debug_cfg: Optional[dict],
):
    """按配置打印补偿前后位置，带全局上限，避免日志刷屏。"""
    if (not debug_cfg) or (not debug_cfg.get("enabled", False)):
        return
    if abs(dt_s) < 1e-9:
        return

    lock = debug_cfg.get("lock")
    if lock is None:
        return

    with lock:
        if debug_cfg["count"] >= debug_cfg["max_print"]:
            return
        debug_cfg["count"] += 1
        idx = debug_cfg["count"]

    old_loc = obj_raw.get("location", {})
    new_loc = obj_new.get("location", {})
    ox, oy, oz = float(old_loc.get("x", 0.0)), float(old_loc.get("y", 0.0)), float(old_loc.get("z", 0.0))
    nx, ny, nz = float(new_loc.get("x", 0.0)), float(new_loc.get("y", 0.0)), float(new_loc.get("z", 0.0))
    dx, dy, dz = nx - ox, ny - oy, nz - oz
    tid = obj_raw.get("track_id", "NA")
    ctype = obj_raw.get("type", "unknown")
    cam_dir = cam_blob.get("cam_dir", "unknown_cam")

    print(
        f"[DBG_MOTION {idx}/{debug_cfg['max_print']}] "
        f"cam={cam_dir} track_id={tid} type={ctype} dt={dt_s:.6f}s "
        f"old=({ox:.6f},{oy:.6f},{oz:.6f}) "
        f"new=({nx:.6f},{ny:.6f},{nz:.6f}) "
        f"delta=({dx:.6f},{dy:.6f},{dz:.6f}) "
        f"img={img_path}"
    )


def make_box_corners_lidar(sample):
    """
    坐标系：LiDAR x左, y后, z上；yaw 绕 +z 右手为正
    局部轴：x=length(l), y=width(w), z=height(h)
    角点顺序：左后下、左后上、右后上、右后下、左前下、左前上、右前上、右前下
    """
    x, y, z = sample["location"]["x"], sample["location"]["y"], sample["location"]["z"]
    l, w, h = sample["size"]["l"], sample["size"]["w"], sample["size"]["h"]
    yaw = sample["rotation"]["yaw"]

    local_corners = np.array([
        [-l / 2.0, +w / 2.0, -h / 2.0],  # 左后下
        [-l / 2.0, +w / 2.0, +h / 2.0],  # 左后上
        [-l / 2.0, -w / 2.0, +h / 2.0],  # 右后上
        [-l / 2.0, -w / 2.0, -h / 2.0],  # 右后下
        [+l / 2.0, +w / 2.0, -h / 2.0],  # 左前下
        [+l / 2.0, +w / 2.0, +h / 2.0],  # 左前上
        [+l / 2.0, -w / 2.0, +h / 2.0],  # 右前上
        [+l / 2.0, -w / 2.0, -h / 2.0],  # 右前下
    ], dtype=np.float64)

    r = R.from_euler('xyz', [0, 0, yaw], degrees=False)
    center = np.array([x, y, z], dtype=np.float64)
    corners_lidar = np.asarray([np.dot(r.as_matrix(), corner) + center for corner in local_corners])

    forward_local = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    fwd_lidar = np.dot(r.as_matrix(), forward_local)

    whl = (w, h, l)
    return corners_lidar, fwd_lidar, center, whl


def lidar_to_camera(corners_lidar, fwd_lidar, center_lidar, cam_extrinsic):
    """与可视化脚本保持一致的外参转换"""
    extrinsic = _flatten_list_once(cam_extrinsic)
    t_cam_lidar = np.asarray(extrinsic[:3])
    r_cam_lidar = R.from_quat(extrinsic[3:])

    r_lidar_cam, t_lidar_cam = inverse_r_t(r_cam_lidar, t_cam_lidar)

    corners_cam = np.asarray([np.dot(r_lidar_cam.as_matrix(), corner) + t_lidar_cam for corner in corners_lidar])
    center_cam = np.dot(r_lidar_cam.as_matrix(), center_lidar) + t_lidar_cam
    fwd_cam = np.dot(r_lidar_cam.as_matrix(), fwd_lidar)

    x_axis = fwd_cam / (np.linalg.norm(fwd_cam) + 1e-9)
    ref = np.array([0.0, 1.0, 0.0])
    z_axis = np.cross(x_axis, ref)
    if np.linalg.norm(z_axis) < 1e-6:
        ref = np.array([0.0, 0.0, 1.0])
        z_axis = np.cross(x_axis, ref)
    z_axis /= (np.linalg.norm(z_axis) + 1e-9)
    y_axis = np.cross(z_axis, x_axis)
    y_axis /= (np.linalg.norm(y_axis) + 1e-9)
    R_cam_obj = np.stack([x_axis, y_axis, z_axis], axis=1)
    rot_cam_quat = R.from_matrix(R_cam_obj).as_quat().tolist()

    return corners_cam, center_cam, fwd_cam, rot_cam_quat


def project_points_camKD(
    corners_cam: np.ndarray,
    K,
    D,
    cam_type: str,
    image_width: int,
    image_height: int
) -> Optional[np.ndarray]:
    """
    同时支持 pinhole_camera / fisheye_camera 的 3D→2D 投影
    """
    if corners_cam.shape != (8, 3):
        return None
    if not np.isfinite(corners_cam).all():
        return None

    pts = corners_cam.copy()

    # ========= Step 1: 简单可见性检查（无畸变，宽松） =========
    K = np.asarray(K, dtype=np.float64)
    fx, fy, cx, cy = K[0, 0], K[1, 1], K[0, 2], K[1, 2]

    margin = 0.3  # 你当前设置

    any_inside = False
    for p in pts:
        if p[2] <= 0:
            continue
        u = fx * p[0] / p[2] + cx
        v = fy * p[1] / p[2] + cy
        if (-image_width * margin <= u < image_width * (1 + margin) and
                -image_height * margin <= v < image_height * (1 + margin)):
            any_inside = True
            break

    if not any_inside:
        return None

    # ========= Step 2: 深度截断 =========
    pts[:, 2] = np.maximum(pts[:, 2], 0.1)

    # ========= Step 3: 根据相机模型投影 =========
    try:
        rvec = np.zeros((3, 1), dtype=np.float64)
        tvec = np.zeros((3, 1), dtype=np.float64)

        if cam_type == "fisheye_camera":
            D = np.asarray(D, dtype=np.float64).reshape(-1)
            if D.size != 4:
                print(f"[WARN] fisheye D 维度错误: {D.size}")
                return None

            imgpts, _ = cv2.fisheye.projectPoints(
                pts.reshape(-1, 1, 3),
                rvec,
                tvec,
                K,
                D.reshape(4, 1)
            )
        else:
            D = np.asarray(D, dtype=np.float64).reshape(-1)
            if D.size not in (4, 5, 8):
                # 仅 warn，不改变逻辑
                print(f"[WARN] pinhole D 维度异常: {D.size}")

            imgpts, _ = cv2.projectPoints(
                pts.reshape(-1, 1, 3),
                rvec,
                tvec,
                K,
                D
            )

        uv = imgpts.reshape(-1, 2)

        # ========= Step 4: 合理性检查 =========
        if not np.isfinite(uv).all():
            return None

        max_coord = max(image_width, image_height) * 2.0
        if np.any(np.abs(uv) > max_coord):
            return None

        return uv

    except Exception as e:
        print(f"[WARN] 投影失败 ({cam_type}): {e}")
        return None


def make_bbox2d(c2d):
    if c2d is None or len(c2d) == 0:
        return [0, 0, 0, 0]
    x1 = float(np.min(c2d[:, 0]))
    y1 = float(np.min(c2d[:, 1]))
    x2 = float(np.max(c2d[:, 0]))
    y2 = float(np.max(c2d[:, 1]))
    return [x1, y1, x2, y2]


def is_abnormal_bbox2d(
    bbox2d: List[float],
    imgW: int,
    imgH: int,
    max_aspect: float = 10.0,
    min_wh_px: float = 2.0,
    max_area_ratio: float = 0.98,   # ✅ 新增：面积超过 90% 认为异常全屏框
    min_area_ratio: float = 1e-6,   # ✅ 可选：极小面积也过滤（线框/数值怪）
    max_oob_ratio: float = 0.60,    # ✅ 可选：越界面积比例太高也过滤
) -> bool:
    if bbox2d is None or len(bbox2d) != 4:
        return True

    x1, y1, x2, y2 = bbox2d
    arr = np.array([x1, y1, x2, y2], dtype=np.float64)
    if not np.isfinite(arr).all():
        return True

    w = float(x2 - x1)
    h = float(y2 - y1)
    if w <= 0 or h <= 0:
        return True

    # 线框
    if w < min_wh_px or h < min_wh_px:
        return True

    # 细长条（长宽比）
    ar = w / (h + 1e-9)
    if ar > max_aspect or ar < (1.0 / max_aspect):
        return True

    # # ✅ 新增：全屏/超大框过滤（面积占比）
    # area = w * h
    # img_area = float(imgW) * float(imgH)
    # area_ratio = area / (img_area + 1e-9)
    #
    # if area_ratio > max_area_ratio:
    #     return True

    return False



def is_ego_vehicle_bbox(
    center_cam: np.ndarray,
    max_distance: float = 1.5,
) -> bool:
    """判断是否为自车3D框（基于相机坐标系下的中心点位置）。
    
    自车框通常在相机坐标系下距离原点很近，xyz值较小。
    
    Args:
        center_cam: 相机坐标系下的中心点 [x, y, z]
        max_distance: 最大距离阈值（米），默认1.5米。如果中心点到原点的距离小于此值，认为是自车框
        
    Returns:
        True 表示是自车框，应该被过滤掉
    """
    if center_cam is None or len(center_cam) < 3:
        return False
    
    # 计算中心点到原点的距离
    distance = np.linalg.norm(center_cam)
    
    # 如果距离小于阈值，认为是自车框
    if distance < max_distance:
        return True
    
    # 额外检查：如果x, y, z的绝对值都很小，也可能是自车框
    abs_xyz = np.abs(center_cam)
    if np.all(abs_xyz < max_distance):  # x, y, z 都小于阈值
        return True
    
    return False


def compute_theta_alpha(fwd_cam, center_cam):
    if np.linalg.norm(fwd_cam) < 1e-6 or np.linalg.norm(center_cam[:2]) < 1e-6:
        return 0.0, 0.0
    theta = np.arctan2(fwd_cam[0], fwd_cam[2])
    obs = np.arctan2(center_cam[0], center_cam[2])
    alpha = theta - obs
    return normalize_angle(theta), normalize_angle(alpha)


# ========= 主处理函数 =========
def load_info_json(info_json_path: str) -> dict:
    info = read_json(info_json_path)
    sensors = []
    for s in info.get("sensors", []):
        if s.get("type") in ("pinhole_camera", "fisheye_camera") and s.get("enable", False):
            item = dict(s)
            if "intrinsic" in item and "D" in item["intrinsic"]:
                item["intrinsic"]["D"] = _flatten_list_once(item["intrinsic"]["D"])
            if "extrinsic" in item and "to_lidar_main" in item["extrinsic"]:
                item["extrinsic"]["to_lidar_main"] = _flatten_list_once(item["extrinsic"]["to_lidar_main"])
            sensors.append(item)
    info["sensors"] = sensors
    return info


def build_sensor_lookup(info: dict) -> Dict[str, dict]:
    lut = {}
    for s in info.get("sensors", []):
        lut[s["name"]] = s
    return lut


def discover_timestamps(root_parsed_data_dir: str) -> List[str]:
    """返回 parsed_data 下的所有时间戳目录名"""
    if not os.path.isdir(root_parsed_data_dir):
        return []
    ts_dirs = [d for d in os.listdir(root_parsed_data_dir)
               if os.path.isdir(os.path.join(root_parsed_data_dir, d))]
    ts_dirs.sort()
    return ts_dirs


def parse_clip_date_from_name(name: str) -> Optional[Tuple[int, int, int]]:
    m = re.search(r"_(\d{4})_(\d{2})_(\d{2})_", name)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def find_info_json_for_root(root: str, override_info: Optional[str]) -> Optional[str]:
    if override_info and os.path.isfile(override_info):
        return override_info
    clip_date = parse_clip_date_from_name(os.path.basename(os.path.normpath(root)))
    if clip_date:
        month_day = (clip_date[1], clip_date[2])
        info_path = CALIB_AFTER if month_day >= CALIB_MONTH_DAY_CUTOFF else CALIB_BEFORE
        if os.path.isfile(info_path):
            print(f"[INFO] root={root} 按 clip 月日 {clip_date[1]:02d}-{clip_date[2]:02d} 选择标定: {info_path}")
            return info_path
    cand = os.path.join(root, "calib_template.json")
    return cand if os.path.isfile(cand) else None


def resolve_cam_mapping(cam_dirs: List[str], info: dict, cam_map: Optional[Dict[str, str]]) -> Dict[str, str]:
    """返回 cam_dir -> sensor_name 的映射"""
    lut = build_sensor_lookup(info)
    sensors = sorted(info.get("sensors", []), key=lambda s: s["name"])
    mapping = {}

    if cam_map:
        for cdir in cam_dirs:
            sname = cam_map.get(cdir)
            if sname in lut:
                mapping[cdir] = sname
            else:
                if sname is not None:
                    print(f"[WARN] cam_map 指向未知 sensor_name: {cdir} -> {sname}，将尝试自动匹配")
        cam_dirs_unmatched = [c for c in cam_dirs if c not in mapping]
    else:
        cam_dirs_unmatched = cam_dirs[:]

    for cdir in cam_dirs_unmatched[:]:
        if cdir in lut:
            mapping[cdir] = cdir
            cam_dirs_unmatched.remove(cdir)

    if cam_dirs_unmatched and len(cam_dirs) == len(sensors):
        remaining = [s for s in sensors if s["name"] not in mapping.values()]
        for cdir, s in zip(sorted(cam_dirs_unmatched), remaining):
            mapping[cdir] = s["name"]
        cam_dirs_unmatched = []

    if cam_dirs_unmatched:
        print(f"[WARN] 无法为这些相机目录找到匹配的 sensor：{cam_dirs_unmatched}，将跳过。")

    return mapping

def count_corners_inside_image(corners2d: np.ndarray, imgW: int, imgH: int, margin_px: float = 0.0) -> int:
    """
    统计投影后的 8 个角点中，有多少个点落在图像范围内
    margin_px: 可选容忍边界（默认0），比如设置 1~2 可以减少边界抖动误杀
    """
    if corners2d is None:
        return 0
    uv = np.asarray(corners2d, dtype=np.float64).reshape(-1, 2)
    if uv.shape[0] != 8 or (not np.isfinite(uv).all()):
        return 0

    x = uv[:, 0]
    y = uv[:, 1]
    inside = (x >= -margin_px) & (x < imgW + margin_px) & (y >= -margin_px) & (y < imgH + margin_px)
    return int(np.sum(inside))



def process_one_cam_for_image(img_path: str,
                              objs3d: list,
                              cam_blob: dict,
                              motion_dt_s: float = 0.0,
                              ego_vel_lidar: Optional[np.ndarray] = None,
                              velocity_mode: str = "relative",
                              debug_cfg: Optional[dict] = None) -> Tuple[list, Set[str]]:
    """返回当前图片在该相机下的标注列表和出现的类别集合"""
    anns_this_img = []
    cats_this_img: Set[str] = set()

    K = cam_blob["K"]
    D = cam_blob["D"]
    extr = cam_blob["extrinsic"]
    imgW, imgH = int(cam_blob["width"]), int(cam_blob["height"])

    for obj in objs3d:
        try:
            obj_use = compensate_obj_position_by_velocity(
                obj=obj,
                dt_s=motion_dt_s,
                ego_vel_lidar=ego_vel_lidar,
                velocity_mode=velocity_mode
            )
            maybe_print_motion_debug(obj, obj_use, motion_dt_s, img_path, cam_blob, debug_cfg)
            category_name = str(obj.get("type", "unknown"))

            corners_lidar, fwd_lidar, center_lidar, whl = make_box_corners_lidar(obj_use)

            corners_cam, center_cam, fwd_cam, rot_cam_quat = lidar_to_camera(
                corners_lidar, fwd_lidar, center_lidar, extr
            )

            # ✅ 过滤自车3D框：如果中心点距离原点太近（小于1.5米），认为是自车框，跳过
            if is_ego_vehicle_bbox(center_cam, max_distance=1.5):
                continue

            corners2d = project_points_camKD(
                corners_cam,
                K,
                D,
                cam_blob["type"],
                imgW,
                imgH
            )
            if corners2d is None:
                continue

            inside_cnt = count_corners_inside_image(corners2d, imgW, imgH, margin_px=0.0)
            if inside_cnt <= 1:
                continue

            theta, alpha = compute_theta_alpha(fwd_cam, center_cam)
            theta = theta - np.pi / 2

            bbox2d = make_bbox2d(corners2d)

            # ✅ 你现在的设置：max_aspect=10.0, min_wh_px=2.0（已去除面积过滤）
            if is_abnormal_bbox2d(bbox2d, imgW, imgH,
                                  max_aspect=10.0, min_wh_px=2.0,
                                  max_area_ratio=0.98, max_oob_ratio=0.60):
                continue

            anns_this_img.append({
                "category_name": category_name,
                "score_3d": float(obj.get("score_3d", 1.0)),
                "corners2d": corners2d.astype(np.float32).tolist(),
                "corners_cam": corners_cam.astype(np.float32).tolist(),
                "bbox2d": [float(x) for x in bbox2d],
                "xyz": [float(center_cam[0]), float(center_cam[1]), float(center_cam[2])],
                "whl": [float(whl[0]), float(whl[1]), float(whl[2])],
                "theta": float(theta),
                "alpha": float(alpha),
                "rot_cam_quat": [float(q) for q in rot_cam_quat],
                "track_id": obj.get("track_id", "NA"),
                "velocity": copy.deepcopy(obj.get("velocity", {})),
                "global_velocity": copy.deepcopy(obj.get("global_velocity", {})),
            })
            cats_this_img.add(category_name)

        except Exception as e:
            print(f"[ERROR] 处理对象失败: {e}")
            continue

    return anns_this_img, cats_this_img


def _task_process_image(index: int,
                        img_path: str,
                        objs3d: list,
                        cam_blob: dict,
                        calib_blob: dict,
                        motion_dt_s: float,
                        ego_vel_lidar: Optional[np.ndarray],
                        velocity_mode: str,
                        debug_cfg: Optional[dict]) -> Tuple[int, str, list, Set[str], dict]:
    """
    线程任务：处理一张图片，返回（index + 结果）
    """
    anns, cats = process_one_cam_for_image(
        img_path=img_path,
        objs3d=objs3d,
        cam_blob=cam_blob,
        motion_dt_s=motion_dt_s,
        ego_vel_lidar=ego_vel_lidar,
        velocity_mode=velocity_mode,
        debug_cfg=debug_cfg
    )
    return index, img_path, anns, cats, calib_blob


def process_one_root(root: str,
                     info_override: Optional[str],
                     cam_map: Optional[Dict[str, str]],
                     global_acc: dict,
                     workers: int,
                     process_cam_dirs: Set[str],
                     async_cam_dirs: Set[str],
                     max_async_dt_s: float,
                     dt_scale: float,
                     velocity_mode: str,
                     debug_cfg: Optional[dict]):
    """
    处理单个根目录，将结果追加到 global_acc（多线程加速）
    """
    parsed_data_dir = os.path.join(root, "parsed_data")
    output_dir = os.path.join(root, "output")

    info_path = find_info_json_for_root(root, info_override)
    if not info_path:
        print(f"[WARN] root={root} 未找到 info.json，已跳过该 root")
        return

    info = load_info_json(info_path)
    sensor_lut = build_sensor_lookup(info)
    if not sensor_lut:
        print(f"[WARN] info.json 中未发现启用的针孔相机，root={root}")
        return

    ts_list = discover_timestamps(parsed_data_dir)
    if not ts_list:
        print(f"[WARN] root={root} 未发现 parsed_data/* 子目录")
        return

    # 线程池：在 root 级别复用，减少反复创建开销
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for ts in ts_list:
            frames_dir_ts = os.path.join(parsed_data_dir, ts, "frames")
            gt_json_dir = os.path.join(output_dir, ts)
            lidar_dir = os.path.join(gt_json_dir, "3D_OD", "lidar")

            if not os.path.isdir(frames_dir_ts):
                print(f"[WARN] 缺少 frames 目录：{frames_dir_ts}，跳过 {ts}")
                continue
            if not os.path.isdir(lidar_dir):
                print(f"[WARN] 缺少 lidar 目录：{lidar_dir}，跳过 {ts}")
                continue

            lidar_paths = sorted(glob.glob(os.path.join(lidar_dir, "*.json")))
            if not lidar_paths:
                print(f"[WARN] 无 3D_OD/lidar/*.json：{lidar_dir}，跳过 {ts}")
                continue

            # 提交任务（保持原始顺序索引）
            futures = []
            idx = 0

            for lidar_json in lidar_paths:
                data = read_sense3d(lidar_json)
                if data is None:
                    continue
                lid_ts = os.path.splitext(os.path.basename(lidar_json))[0]

                cam_root = os.path.join(frames_dir_ts, lid_ts, "images")
                if not os.path.isdir(cam_root):
                    continue

                cam_dirs = [d for d in os.listdir(cam_root)
                            if os.path.isdir(os.path.join(cam_root, d))]
                cam_dirs.sort()
                if process_cam_dirs:
                    cam_dirs = [d for d in cam_dirs if d in process_cam_dirs]
                if not cam_dirs:
                    continue

                cam_dir_to_sensor = resolve_cam_mapping(cam_dirs, info, cam_map)

                camblob_cache = {}
                for cam_dir, sensor_name in cam_dir_to_sensor.items():
                    sensor = sensor_lut.get(sensor_name)
                    if sensor is None:
                        print(f"[WARN] 未找到 sensor_name={sensor_name}，跳过相机目录 {cam_dir}")
                        continue
                    camblob = make_camera_blob(sensor)
                    camblob["cam_dir"] = cam_dir
                    camblob_cache[cam_dir] = camblob

                objs3d = data["3d_od"]["annotations"]
                lidar_vel = data["3d_od"].get("lidar_velocity", {})
                ego_vel_lidar = np.array([
                    float(lidar_vel.get("vx", 0.0)),
                    float(lidar_vel.get("vy", 0.0)),
                    float(lidar_vel.get("vz", 0.0)),
                ], dtype=np.float64)

                for cam_dir, cam_blob in camblob_cache.items():
                    img_dir = os.path.join(cam_root, cam_dir)
                    img_files = [f for f in os.listdir(img_dir)
                                 if f.lower().endswith((".jpg", ".jpeg", ".png", ".bmp"))]
                    img_files.sort()
                    if not img_files:
                        continue

                    calib_blob = {
                        "K": cam_blob["K"], "D": cam_blob["D"], "P": cam_blob["P"],
                        "width": cam_blob["width"], "height": cam_blob["height"],
                        "camera": cam_blob["name"], "cam_dir": cam_dir,
                        "root": root, "ts": ts, "lidar_ts": lid_ts
                    }

                    for fn in img_files:
                        img_path = os.path.join(img_dir, fn)
                        motion_dt_s = 0.0
                        if cam_dir in async_cam_dirs:
                            img_ts = parse_timestamp_us_from_stem(os.path.splitext(fn)[0])
                            lidar_ts = parse_timestamp_us_from_stem(lid_ts)
                            if img_ts is not None and lidar_ts is not None:
                                raw_dt_s = (img_ts - lidar_ts) / 1e6
                                if abs(raw_dt_s) > max_async_dt_s:
                                    print(f"[WARN] 跳过超阈值时差图片: cam={cam_dir}, "
                                          f"img={img_ts}, lidar={lidar_ts}, dt={raw_dt_s:.6f}s")
                                    continue
                                motion_dt_s = raw_dt_s * dt_scale

                        # 提交任务：一张图片（顺序索引 idx 保留）
                        futures.append(ex.submit(
                            _task_process_image,
                            idx, img_path, objs3d, cam_blob, copy.deepcopy(calib_blob),
                            motion_dt_s, ego_vel_lidar, velocity_mode, debug_cfg
                        ))
                        idx += 1

            if not futures:
                continue

            # 收集结果（先按完成顺序拿到，然后按 idx 排序，保证输出顺序不变）
            results = [None] * len(futures)
            for fu in as_completed(futures):
                index, img_path, anns, cats, calib_blob = fu.result()
                results[index] = (img_path, anns, cats, calib_blob)

            # 按原始顺序写入 global_acc（逻辑不变）
            for item in results:
                if item is None:
                    continue
                img_path, anns, cats, calib_blob = item
                if anns:
                    global_acc["images"].append(img_path)
                    global_acc["annotations"].append(anns)
                    global_acc["calibrations"].append(calib_blob)
                    global_acc["is_labeled_3d"].append(True)
                    global_acc["total"] += 1
                    for c in cats:
                        global_acc["categories"].add(c)


# ========= 主流程 =========
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--roots', nargs='+', required=True,
                    help='多个根目录，每个目录应包含 output/ 与 parsed_data/')
    ap.add_argument('--info_json', default='',
                    help='全局 info.json（优先级高于各 root 下的 calib_template.json）')
    ap.add_argument('--out_json', required=True, help='合并后的总 JSON 输出路径')
    ap.add_argument('--cam_map_json', default='', help='可选：cam_dir->sensor_name 映射 JSON 文件')
    ap.add_argument('--workers', type=int, default=32,
                    help='线程数（默认=CPU核心数）')
    ap.add_argument('--process_cam_dirs', nargs='*', default=['cam12', 'cam13'],
                    help='仅处理这些相机目录（默认: cam12 cam13）')
    ap.add_argument('--async_cam_dirs', nargs='*', default=['cam12', 'cam13'],
                    help='需要按速度进行时差补偿的相机目录名（默认: cam12 cam13）')
    ap.add_argument('--max_async_dt_s', type=float, default=0.03,
                    help='时差最大绝对值，超过则跳过该图片（默认: 0.03s）')
    ap.add_argument('--dt_scale', type=float, default=1.0,
                    help='补偿时对时间差的缩放系数（默认: 1.0）')
    ap.add_argument('--velocity_mode', choices=['relative', 'absolute'], default='relative',
                    help='速度语义：relative=相对速度(默认), absolute=绝对速度')
    ap.add_argument('--debug_motion_positions', action='store_true',
                    help='打印补偿前后位置（仅在存在时差补偿时打印）')
    ap.add_argument('--debug_motion_max_print', type=int, default=200,
                    help='最多打印多少条补偿前后位置日志（默认: 200）')

    args = ap.parse_args()

    cam_map = None
    if args.cam_map_json:
        if os.path.isfile(args.cam_map_json):
            cam_map = read_json(args.cam_map_json)
            if not isinstance(cam_map, dict):
                raise ValueError("--cam_map_json 文件内容必须是 dict")
        else:
            print(f"[WARN] 未找到 --cam_map_json 文件：{args.cam_map_json}，将尝试自动匹配")

    global_acc = dict(
        images=[], annotations=[], calibrations=[], is_labeled_3d=[],
        total=0, categories=set()
    )
    process_cam_dirs = set(args.process_cam_dirs or [])
    async_cam_dirs = set(args.async_cam_dirs or [])
    debug_cfg = {
        "enabled": bool(args.debug_motion_positions),
        "max_print": int(max(0, args.debug_motion_max_print)),
        "count": 0,
        "lock": threading.Lock()
    }

    for root in args.roots:
        if not os.path.isdir(root):
            print(f"[WARN] 非目录或不存在：{root}，跳过")
            continue
        print(f"[INFO] 处理根目录: {root}")
        process_one_root(
            root=root,
            info_override=args.info_json if args.info_json else None,
            cam_map=cam_map,
            global_acc=global_acc,
            workers=args.workers,
            process_cam_dirs=process_cam_dirs,
            async_cam_dirs=async_cam_dirs,
            max_async_dt_s=args.max_async_dt_s,
            dt_scale=args.dt_scale,
            velocity_mode=args.velocity_mode,
            debug_cfg=debug_cfg
        )

    out = {
        "categories": sorted(global_acc["categories"]),
        "images": global_acc["images"],
        "annotations": global_acc["annotations"],
        "calibrations": global_acc["calibrations"],
        "is_labeled_3d": global_acc["is_labeled_3d"],
        "total_frames": global_acc["total"]
    }
    write_json(out, args.out_json)

    print(f"[OK] 导出完成：{args.out_json}")
    print(f"  images: {len(global_acc['images'])}")
    print(f"  annotations lists: {len(global_acc['annotations'])}")
    print(f"  total_frames: {global_acc['total']}")
    print(f"  categories: {out['categories']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
