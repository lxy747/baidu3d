#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对齐可视化脚本版本：把 cam0 图像通过 remap 映射到 cam13，并生成 cam13 对应的标注 JSON。

重要假设：
- 输入 JSON 的 `annotations` 中的 3D 信息（xyz/whl/theta/rot_cam_quat 等）在“相机坐标系下”与 cam0 相同约定下是可直接复用的；
  本脚本主要同步 images/calibrations，并可选地同步 bbox2d/corners2d（若存在）。
- 仅处理 images 路径中包含 `cam0` 的条目；输出 images/annotations/calibrations 会压缩成 cam13 子集。
"""

import argparse
import copy
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np


# ========== cam0 (src, fisheye) ==========
K0 = np.array(
    [
        [2460.8134115932057, 0.0, 1918.1668752052888],
        [0.0, 2462.3392996775838, 1065.9724136685916],
        [0.0, 0.0, 1.0],
    ],
    dtype=np.float64,
)

D0 = np.array(
    [
        -0.3365897949724297,
        0.1883097673328763,
        -0.11034826769185631,
        0.03015993477637032,
    ],
    dtype=np.float64,
)

SIZE0 = (3840, 2160)  # (W, H)


# ========== cam13 (dst) ==========
K13 = np.array(
    [
        [2058.012, 0, 1008.57],
        [0, 2055.99, 497.387],
        [0, 0, 1],
    ],
    dtype=np.float64,
)

D13 = np.array(
    [
        -14.749259753637805,
        49.68008267443943,
        -0.0028350968596307364,
        -0.0013134814120384073,
        1.7320199424661602,
        -14.436796102414291,
        45.06078124698244,
        17.414177893438737,
    ],
    dtype=np.float64,
)

SIZE13 = (1920, 1080)  # (W, H)

DEFAULT_DATE_ROOT_MAP = {
    "250925": "/defaultShare/3D_Datasets/baidu_3D_new/250925",
    "251014": "/defaultShare/3D_Datasets/baidu_3D_new/251014",
    "251021": "/defaultShare/3D_Datasets/baidu_3D_new/251021",
    "251027": "/defaultShare/3D_Datasets/baidu_3D_new/251027",
    "250908": "/defaultShare/3D_Datasets/baidu_3D_new/250908_17",
    "250917": "/defaultShare/3D_Datasets/baidu_3D_new/250908_17",
    "251105": "/defaultShare/3D_Datasets/baidu_3D_new/251105",
    "251115": "/defaultShare/3D_Datasets/baidu_3D_new/251115",
    "251107_27": "/defaultShare/3D_Datasets/baidu_3D_new/251107_27",
    "251121_7": "/defaultShare/3D_Datasets/baidu_3D_new/251121_7",
    "251125": "/defaultShare/3D_Datasets/baidu_3D_new/251125",
    "251201": "/defaultShare/3D_Datasets/baidu_3D_new/251201",
    "251107_28": "/defaultShare/3D_Datasets/baidu_3D_new/251107_28",
    "251226_21": "/defaultShare/3D_Datasets/baidu_3D_new/251226_21",
    "251226_7": "/defaultShare/3D_Datasets/baidu_3D_new/251226_7",
    "260130_11": "/defaultShare/3D_Datasets/baidu_3D_new/260130_11",
    "260203_04": "/defaultShare/3D_Datasets/baidu_3D_new/260203_04",
    "260206_30": "/defaultShare/3D_Datasets/baidu_3D_new/260206_30",
    "260209_26": "/defaultShare/3D_Datasets/baidu_3D_new/260209_26",
    "260227_29": "/defaultShare/3D_Datasets/baidu_3D_new/260227_29",
    "251121_17": "/defaultShare/3D_Datasets/baidu_3D_new/251121_17",
}


def rewrite_img_path_by_date_root(img_path: str, date_root_map: dict) -> str:
    """
    你的数据里旧 img_path 失效时，用日期根目录映射重写路径。

    规则：
    - 从原始路径里找 date_root_map 的 key（例如 250925 / 251107_27）
    - 输出采用“扁平化文件布局”：
      {new_root}/{cam_prefix}_{basename}
      例如 /defaultShare/3D_Datasets/baidu_3D_new/250925/cam0_1755xxxx.jpg
    - 若没匹配到 key，则原样返回
    """
    p = str(img_path)
    if not date_root_map:
        return p

    # 优先匹配更长的 key，避免 "251107" 误命中 "251107_27" 这类情况
    keys = sorted([str(k) for k in date_root_map.keys()], key=len, reverse=True)
    hit = None
    for k in keys:
        if k in p:
            hit = k
            break
    if hit is None:
        return p

    new_root = str(date_root_map.get(hit))
    if not new_root:
        return p

    base = os.path.basename(p)
    cam_match = re.search(r"/(cam\d+)/", p)
    cam_prefix = cam_match.group(1) if cam_match else None
    if cam_prefix:
        return os.path.join(new_root, f"{cam_prefix}_{base}")
    return os.path.join(new_root, base)


def resolve_readable_img_path(img_path: str, date_root_map: dict):
    """
    返回 (resolved_path, cam_prefix)：
    - resolved_path: 可能被重写后的路径
    - cam_prefix: 从路径中提取的 camxx（例如 cam12），提取不到则为 None
    """
    p = str(img_path)
    cam_match = re.search(r"/(cam\d+)/", p)
    cam_prefix = cam_match.group(1) if cam_match else None
    return rewrite_img_path_by_date_root(p, date_root_map), cam_prefix


def should_force_rewrite_img_path(img_path: str, force_flag: bool) -> bool:
    """
    当你不希望脚本触碰旧根目录（例如 /ground_truth_data）时，强制先重写再读图。
    """
    if force_flag:
        return True
    p = str(img_path)
    return p.startswith("/ground_truth_data/")


def safe_mkdir(path: str):
    Path(path).mkdir(parents=True, exist_ok=True)


def read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(data: dict, path: str):
    out_dir = os.path.dirname(path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def build_map():
    """
    构建 cam0 -> cam13 的 remap map（用于 remap 图像）。

    和 `cam0_cam13_vis.py` 保持一致：
    mapx/mapy 是 remap 里“dst -> src”的采样坐标；
    这里直接复刻 cam0_cam13_vis.py 的建表方式。
    """
    w, h = SIZE13
    xs, ys = np.meshgrid(np.arange(w), np.arange(h))
    pts = np.stack([xs, ys], axis=-1).astype(np.float32).reshape(-1, 1, 2)

    undist = cv2.undistortPoints(pts, K13, D13)
    rays = np.concatenate(
        [undist, np.ones((undist.shape[0], 1, 1), dtype=np.float32)],
        axis=2,
    )

    rvec = np.zeros(3, dtype=np.float64)
    tvec = np.zeros(3, dtype=np.float64)
    imgpts, _ = cv2.fisheye.projectPoints(rays, rvec, tvec, K0, D0)
    imgpts = imgpts.reshape(h, w, 2)
    return imgpts[:, :, 0].astype(np.float32), imgpts[:, :, 1].astype(np.float32)


def rotmat_from_euler_deg(yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0):
    """
    右手系，采用相机坐标系约定：
    - x: 右
    - y: 下
    - z: 前
    yaw: 绕 y 轴（左右摆头）
    pitch: 绕 x 轴（抬头/低头）
    roll: 绕 z 轴（旋转）
    返回: 3x3 (float32)
    """
    yaw = np.deg2rad(float(yaw_deg))
    pitch = np.deg2rad(float(pitch_deg))
    roll = np.deg2rad(float(roll_deg))

    cy, sy = np.cos(yaw), np.sin(yaw)
    cx, sx = np.cos(pitch), np.sin(pitch)
    cz, sz = np.cos(roll), np.sin(roll)

    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float32)
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=np.float32)
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=np.float32)
    return (ry @ rx @ rz).astype(np.float32)


def build_map_tunable(
    yaw_deg=0.0,
    pitch_deg=0.0,
    roll_deg=0.0,
    cx_offset_px=0.0,
    cy_offset_px=0.0,
    focal_scale=1.0,
):
    """
    可调版 remap（dst->src 采样表）：
    - yaw/pitch/roll: 改变“虚拟 cam13”的视角
    - cx/cy_offset: 改变虚拟 cam13 的主点（等效整体平移视野）
    - focal_scale: 缩放 fx/fy（<1 视野更宽）
    """
    w, h = SIZE13
    xs, ys = np.meshgrid(np.arange(w), np.arange(h))
    pts = np.stack([xs, ys], axis=-1).astype(np.float32).reshape(-1, 1, 2)

    k = K13.copy().astype(np.float64)
    k[0, 0] *= float(focal_scale)
    k[1, 1] *= float(focal_scale)
    k[0, 2] += float(cx_offset_px)
    k[1, 2] += float(cy_offset_px)

    undist = cv2.undistortPoints(pts, k, D13)  # Nx1x2 normalized
    rays = np.concatenate(
        [undist, np.ones((undist.shape[0], 1, 1), dtype=np.float32)],
        axis=2,
    )  # Nx1x3

    r = rotmat_from_euler_deg(yaw_deg=yaw_deg, pitch_deg=pitch_deg, roll_deg=roll_deg)
    rays = (rays.reshape(-1, 3) @ r.T).reshape(-1, 1, 3)

    rvec = np.zeros(3, dtype=np.float64)
    tvec = np.zeros(3, dtype=np.float64)
    imgpts, _ = cv2.fisheye.projectPoints(rays, rvec, tvec, K0, D0)
    imgpts = imgpts.reshape(h, w, 2)
    return imgpts[:, :, 0].astype(np.float32), imgpts[:, :, 1].astype(np.float32)


def build_inverse_map_nearest(mapx, mapy, src_shape, dst_shape):
    """
    近似构建“src像素 -> dst像素”的查表（最近邻）。

    用于把 bbox2d/corners2d 从 cam0 坐标映射到 cam13 坐标。
    """
    src_w, src_h = src_shape
    dst_w, dst_h = dst_shape

    mapx_f = np.asarray(mapx, dtype=np.float32).reshape(-1)
    mapy_f = np.asarray(mapy, dtype=np.float32).reshape(-1)

    # dst pixel coords for each flatten index
    x_dst_all = np.tile(np.arange(dst_w, dtype=np.int32), dst_h)
    y_dst_all = np.repeat(np.arange(dst_h, dtype=np.int32), dst_w)

    x_src_int = np.rint(mapx_f).astype(np.int32)
    y_src_int = np.rint(mapy_f).astype(np.int32)

    valid = (
        (x_src_int >= 0)
        & (x_src_int < src_w)
        & (y_src_int >= 0)
        & (y_src_int < src_h)
        & np.isfinite(mapx_f)
        & np.isfinite(mapy_f)
    )
    if not np.any(valid):
        raise RuntimeError("build_inverse_map_nearest: mapx/mapy 全部无效")

    x_dst_valid = x_dst_all[valid]
    y_dst_valid = y_dst_all[valid]
    x_src_valid = x_src_int[valid]
    y_src_valid = y_src_int[valid]

    dx = mapx_f[valid] - x_src_valid.astype(np.float32)
    dy = mapy_f[valid] - y_src_valid.astype(np.float32)
    dist2 = dx * dx + dy * dy

    src_id = y_src_valid.astype(np.int64) * np.int64(src_w) + x_src_valid.astype(
        np.int64
    )

    # 同一个 src pixel 取 dist 最小的 dst pixel
    order = np.argsort(dist2)
    src_id_sorted = src_id[order]
    first_pos = np.unique(src_id_sorted, return_index=True)[1]
    best_idx = order[first_pos]

    inv_dst_x = np.full((src_h, src_w), -1, dtype=np.int16)
    inv_dst_y = np.full((src_h, src_w), -1, dtype=np.int16)
    inv_dst_x[y_src_valid[best_idx], x_src_valid[best_idx]] = x_dst_valid[best_idx]
    inv_dst_y[y_src_valid[best_idx], x_src_valid[best_idx]] = y_dst_valid[best_idx]
    return inv_dst_x, inv_dst_y


def remap_point_with_neighbor_fallback(x, y, inv_dst_x, inv_dst_y, neighbor=1):
    """
    在逆查表缺失(-1)时，在邻域内做 fallback 找到一个可用 dst 坐标。
    """
    h, w = inv_dst_x.shape
    x0 = int(np.rint(float(x)))
    y0 = int(np.rint(float(y)))
    if not (0 <= x0 < w and 0 <= y0 < h):
        return None

    xd = int(inv_dst_x[y0, x0])
    yd = int(inv_dst_y[y0, x0])
    if xd >= 0 and yd >= 0:
        return float(xd), float(yd)

    for dy in range(-neighbor, neighbor + 1):
        for dx in range(-neighbor, neighbor + 1):
            xx = x0 + dx
            yy = y0 + dy
            if 0 <= xx < w and 0 <= yy < h:
                xd = int(inv_dst_x[yy, xx])
                yd = int(inv_dst_y[yy, xx])
                if xd >= 0 and yd >= 0:
                    return float(xd), float(yd)
    return None


def refine_dst_by_map_xy(
    x,
    y,
    cand_xd,
    cand_yd,
    mapx,
    mapy,
    radius=3,
):
    """
    使用连续的 mapx/mapy 精细修正：
    在以 (cand_xd, cand_yd) 为中心的小窗口内，找到使
    (mapx[yd,xd], mapy[yd,xd]) 最接近 (x,y) 的 (xd,yd)。
    """
    if cand_xd is None or cand_yd is None:
        return None
    dst_h, dst_w = mapx.shape[:2]
    x = float(x)
    y = float(y)
    best = None
    best_dist2 = 1e30
    yd0 = int(cand_yd)
    xd0 = int(cand_xd)

    y_start = max(0, yd0 - radius)
    y_end = min(dst_h - 1, yd0 + radius)
    x_start = max(0, xd0 - radius)
    x_end = min(dst_w - 1, xd0 + radius)

    for yy in range(y_start, y_end + 1):
        for xx in range(x_start, x_end + 1):
            dx = float(mapx[yy, xx]) - x
            dy = float(mapy[yy, xx]) - y
            dist2 = dx * dx + dy * dy
            if dist2 < best_dist2:
                best_dist2 = dist2
                best = (xx, yy)
    return best


def remap_point(
    x,
    y,
    inv_dst_x,
    inv_dst_y,
    mapx,
    mapy,
    neighbor=1,
    refine_radius=3,
):
    """
    把 cam0 的点 (x,y) 映射到 cam13 的点 (xd,yd)。

    步骤：
    1) 用逆查表得到候选 (xd,yd)（初始猜测）
    2) 在候选周围用连续 mapx/mapy 做局部最小化精细修正
    3) 若候选缺失，则在 src 邻域找可用候选再精修
    """
    h, w = inv_dst_x.shape
    x0 = int(np.rint(float(x)))
    y0 = int(np.rint(float(y)))
    if not (0 <= x0 < w and 0 <= y0 < h):
        return None

    # 先用原逆查表取候选
    xd = int(inv_dst_x[y0, x0])
    yd = int(inv_dst_y[y0, x0])
    if xd >= 0 and yd >= 0:
        refined = refine_dst_by_map_xy(
            x=x,
            y=y,
            cand_xd=xd,
            cand_yd=yd,
            mapx=mapx,
            mapy=mapy,
            radius=refine_radius,
        )
        if refined is not None:
            return float(refined[0]), float(refined[1])
        return float(xd), float(yd)

    # 再在 src 邻域找一个可用候选
    for ddy in range(-neighbor, neighbor + 1):
        for ddx in range(-neighbor, neighbor + 1):
            xx = x0 + ddx
            yy = y0 + ddy
            if 0 <= xx < w and 0 <= yy < h:
                xd2 = int(inv_dst_x[yy, xx])
                yd2 = int(inv_dst_y[yy, xx])
                if xd2 >= 0 and yd2 >= 0:
                    refined = refine_dst_by_map_xy(
                        x=x,
                        y=y,
                        cand_xd=xd2,
                        cand_yd=yd2,
                        mapx=mapx,
                        mapy=mapy,
                        radius=refine_radius,
                    )
                    if refined is not None:
                        return float(refined[0]), float(refined[1])
                    return float(xd2), float(yd2)
    return None


def make_bbox2d_from_corners2d(corners2d):
    pts = np.asarray(corners2d, dtype=np.float32).reshape(-1, 2)
    if pts.shape[0] != 8 or not np.isfinite(pts).all():
        return None
    x_min = float(np.min(pts[:, 0]))
    y_min = float(np.min(pts[:, 1]))
    x_max = float(np.max(pts[:, 0]))
    y_max = float(np.max(pts[:, 1]))
    return [x_min, y_min, x_max, y_max]


def is_abnormal_bbox2d(
    bbox2d,
    imgW,
    imgH,
    max_aspect=10.0,
    min_wh_px=2.0,
    max_area_ratio=0.98,
    max_oob_ratio=0.60,
):
    """
    用 bbox2d 的几何统计过滤“异常全屏框/极端越界框”。

    该逻辑与 `cr_baidu_json_12_13.py` 里的异常过滤思想保持一致，但这里做了简化实现，
    目的是剔除你截图里那种 bbox2d 面积占比极大、基本不可能的标注。
    """
    if bbox2d is None or len(bbox2d) != 4:
        return True
    x1, y1, x2, y2 = map(float, bbox2d)
    if not np.isfinite([x1, y1, x2, y2]).all():
        return True
    w = x2 - x1
    h = y2 - y1
    if w <= 0 or h <= 0:
        return True
    if w < min_wh_px or h < min_wh_px:
        return True

    ar = w / (h + 1e-9)
    if ar > max_aspect or ar < (1.0 / max_aspect):
        return True

    area = w * h
    img_area = float(imgW) * float(imgH)
    if img_area <= 0:
        return True
    area_ratio = area / img_area
    if area_ratio > max_area_ratio:
        return True

    # 越界部分占比：用与图像区域的交集来估计
    ix1 = max(0.0, min(x1, x2))
    iy1 = max(0.0, min(y1, y2))
    ix2 = min(float(imgW - 1), max(x1, x2))
    iy2 = min(float(imgH - 1), max(y1, y2))
    inter_w = max(0.0, ix2 - ix1)
    inter_h = max(0.0, iy2 - iy1)
    inter_area = inter_w * inter_h
    oob_area = area - inter_area
    oob_ratio = oob_area / (area + 1e-9)
    if oob_ratio > max_oob_ratio:
        return True

    return False


def remap_bbox2d(bbox2d, inv_dst_x, inv_dst_y, mapx, mapy):
    if bbox2d is None or len(bbox2d) != 4:
        return bbox2d
    x1, y1, x2, y2 = bbox2d
    pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    remapped = []
    for (x, y) in pts:
        p = remap_point(
            x,
            y,
            inv_dst_x=inv_dst_x,
            inv_dst_y=inv_dst_y,
            mapx=mapx,
            mapy=mapy,
            neighbor=1,
            refine_radius=3,
        )
        if p is None:
            return bbox2d  # fallback：宁可不改
        remapped.append(p)
    xs = [p[0] for p in remapped]
    ys = [p[1] for p in remapped]
    return [min(xs), min(ys), max(xs), max(ys)]


def remap_corners2d(corners2d, inv_dst_x, inv_dst_y, mapx, mapy):
    if corners2d is None:
        return corners2d
    pts = np.asarray(corners2d, dtype=np.float32)
    if pts.shape != (8, 2):
        return corners2d
    out = np.zeros((8, 2), dtype=np.float32)
    for i in range(8):
        p = remap_point(
            pts[i, 0],
            pts[i, 1],
            inv_dst_x=inv_dst_x,
            inv_dst_y=inv_dst_y,
            mapx=mapx,
            mapy=mapy,
            neighbor=1,
            refine_radius=3,
        )
        if p is None:
            return corners2d  # fallback：宁可不改
        out[i, 0] = p[0]
        out[i, 1] = p[1]
    return out.tolist()


def quat_xyzw_to_rotmat(quat):
    """
    quat: [qx, qy, qz, qw]（SciPy Rotation.as_quat() 的输出顺序）
    return: 3x3 旋转矩阵（float32）
    """
    q = np.asarray(quat, dtype=np.float64).reshape(-1)
    if q.shape[0] != 4 or not np.isfinite(q).all():
        return None
    qx, qy, qz, qw = q
    n = np.sqrt(qx * qx + qy * qy + qz * qz + qw * qw) + 1e-12
    qx, qy, qz, qw = qx / n, qy / n, qz / n, qw / n

    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz

    rot = np.array(
        [
            [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)],
            [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)],
            [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)],
        ],
        dtype=np.float32,
    )
    return rot


def reconstruct_3d_corners_from_annotation(ann):
    """
    用 ann 里的 (xyz, whl, theta/rot_cam_quat) 重建 8 个 3D 角点（相机坐标系下）。
    - 优先 rot_cam_quat（xyzw）
    - 否则回退 theta（绕 y 轴）
    """
    if not all(k in ann for k in ("xyz", "whl")):
        return None
    try:
        x, y, z = map(float, ann["xyz"])
        w, h, l = map(float, ann["whl"])

        corners_local = np.array(
            [
                [-l / 2, -h / 2, -w / 2],
                [-l / 2, -h / 2, +w / 2],
                [-l / 2, +h / 2, +w / 2],
                [-l / 2, +h / 2, -w / 2],
                [+l / 2, -h / 2, -w / 2],
                [+l / 2, -h / 2, +w / 2],
                [+l / 2, +h / 2, +w / 2],
                [+l / 2, +h / 2, -w / 2],
            ],
            dtype=np.float32,
        )

        if "rot_cam_quat" in ann and ann["rot_cam_quat"] is not None:
            rot = quat_xyzw_to_rotmat(ann["rot_cam_quat"])
            if rot is not None:
                return corners_local @ rot.T + np.array([x, y, z], dtype=np.float32)

        if "theta" not in ann or ann["theta"] is None:
            return None
        theta = float(ann["theta"])
        c, s = np.cos(theta), np.sin(theta)
        ry = np.array(
            [
                [c, 0, s],
                [0, 1, 0],
                [-s, 0, c],
            ],
            dtype=np.float32,
        )
        return corners_local @ ry.T + np.array([x, y, z], dtype=np.float32)
    except Exception:
        return None


def project_points_cam13(pts_cam0, distortion_source="cam13"):
    """
    把 cam0 坐标系下 3D 点投影到 cam13 图像平面（返回 float）。
    这里保持与 cam0_cam13_vis.py 的假设一致：仅用于 remap 对齐场景。
    """
    return project_points_cam13_tunable(
        pts_cam0,
        distortion_source=distortion_source,
        k_override=None,
        view_rot=None,
    )


def project_points_cam13_tunable(
    pts_cam0,
    distortion_source="cam13",
    k_override=None,
    view_rot=None,
):
    """
    可调版投影：与 build_map_tunable() 的虚拟 cam13 保持一致。
    - k_override: 可覆盖 K（例如 focal_scale/cx/cy 后的 K）
    - view_rot: 虚拟视角旋转 R（3x3）
    """
    pts = np.asarray(pts_cam0, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] != 3:
        return None
    if np.any(pts[:, 2] <= 1e-4):
        return None

    rvec = np.zeros(3, dtype=np.float64)
    tvec = np.zeros(3, dtype=np.float64)

    try:
        if view_rot is not None:
            r = np.asarray(view_rot, dtype=np.float32).reshape(3, 3)
            pts = pts @ r

        k_use = K13 if k_override is None else np.asarray(k_override, dtype=np.float64).reshape(3, 3)
        if distortion_source == "cam13":
            imgpts, _ = cv2.projectPoints(pts, rvec, tvec, k_use, D13)
        else:
            pts_in = pts.reshape(-1, 1, 3)
            imgpts, _ = cv2.fisheye.projectPoints(pts_in, rvec, tvec, k_use, D0)
    except Exception:
        return None

    uv = imgpts.reshape(-1, 2)
    if not np.isfinite(uv).all():
        return None
    return uv.astype(np.float32)


def filter_keep_cam0(img_path: str, keep_cam_keyword: str):
    p = str(img_path).lower()
    return keep_cam_keyword.lower() in p


def default_out_img_name(idx: int, img_path: str):
    base = os.path.basename(str(img_path))
    name, ext = os.path.splitext(base)
    return f"cam13_{idx:06d}_{name}{ext}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data_path", required=True, help="输入 json 路径（cam0）")
    ap.add_argument("--output_images_dir", required=True, help="输出 cam13 图像目录")
    ap.add_argument("--output_json_path", required=True, help="输出 cam13 标注 json 路径")
    ap.add_argument("--keep_cam_keyword", default="cam0", help="只处理包含该关键字的图片")
    # 兼容旧参数：该脚本会“自动”重映射标注里的 2D 字段（bbox2d/corners2d），因此这里不再需要开关。
    ap.add_argument(
        "--remap_2d_fields",
        action="store_true",
        help="(兼容参数) 会忽略该开关：只要标注里存在 bbox2d/corners2d 就会同步 remap 到 cam13",
    )
    ap.add_argument("--debug", action="store_true", help="调试输出")
    # ========== 虚拟 cam13 视角调参（与 cam0_cam13_vis.py 一致） ==========
    ap.add_argument("--yaw_deg", type=float, default=0.0, help="虚拟cam13 yaw(度)")
    ap.add_argument("--pitch_deg", type=float, default=5.0, help="虚拟cam13 pitch(度)")
    ap.add_argument("--roll_deg", type=float, default=0.0, help="虚拟cam13 roll(度)")
    ap.add_argument("--cx_offset", type=float, default=0.0, help="输出K13主点cx偏移(px)")
    ap.add_argument("--cy_offset", type=float, default=0.0, help="输出K13主点cy偏移(px)")
    ap.add_argument("--focal_scale", type=float, default=1.0, help="缩放fx/fy. <1更宽视角截断更少")
    ap.add_argument("--workers", type=int, default=1, help="并行 remap 图片和标注的线程数")
    ap.add_argument(
        "--disable_img_path_rewrite",
        action="store_true",
        help="禁用按日期根目录映射重写 img_path（默认开启：原路径读不到时会自动重写再读）",
    )
    ap.add_argument(
        "--force_img_path_rewrite",
        action="store_true",
        help="强制先按日期根目录映射重写 img_path 再读图（避免触碰旧根目录如 /ground_truth_data）",
    )
    args = ap.parse_args()

    safe_mkdir(args.output_images_dir)
    data = read_json(args.data_path)

    images = data.get("images", [])
    annotations = data.get("annotations", [])
    calibrations = data.get("calibrations", [])

    total = min(len(images), len(annotations) if annotations else len(images), len(calibrations) if calibrations else len(images))

    if args.debug:
        print(f"[INFO] total={total}")

    # 输出 json
    out = copy.deepcopy(data)
    out["images"] = []
    out["annotations"] = []
    out["calibrations"] = []
    if isinstance(out.get("is_labeled_3d"), list):
        out["is_labeled_3d"] = []
    out["total_frames"] = 0

    # 统一构建“虚拟 cam13”的内参与视角旋转，并用于 remap + 3D->2D 投影生成 bbox2d
    k_vis = K13.copy().astype(np.float64)
    k_vis[0, 0] *= float(args.focal_scale)
    k_vis[1, 1] *= float(args.focal_scale)
    k_vis[0, 2] += float(args.cx_offset)
    k_vis[1, 2] += float(args.cy_offset)
    r_vis = rotmat_from_euler_deg(yaw_deg=args.yaw_deg, pitch_deg=args.pitch_deg, roll_deg=args.roll_deg)

    mapx, mapy = build_map_tunable(
        yaw_deg=args.yaw_deg,
        pitch_deg=args.pitch_deg,
        roll_deg=args.roll_deg,
        cx_offset_px=args.cx_offset,
        cy_offset_px=args.cy_offset,
        focal_scale=args.focal_scale,
    )
    if args.debug:
        print("[INFO] building inverse map for bbox2d/corners2d...")
    inv_dst_x, inv_dst_y = build_inverse_map_nearest(
        mapx, mapy, src_shape=SIZE0, dst_shape=SIZE13
    )

    def process_one_item(task):
        task_idx, idx = task
        img_path = images[idx]
        if not filter_keep_cam0(img_path, args.keep_cam_keyword):
            return None

        img_path_raw = str(img_path)
        img_path_try = img_path_raw

        # 若强制重写（或来自 /ground_truth_data），则先重写再读，避免触碰旧根目录
        if (not args.disable_img_path_rewrite) and should_force_rewrite_img_path(
            img_path_raw, args.force_img_path_rewrite
        ):
            img_path_try2, cam_prefix = resolve_readable_img_path(
                img_path_raw, DEFAULT_DATE_ROOT_MAP
            )
            if args.debug:
                print(
                    f"[INFO] rewrite img_path(force): {img_path_raw} -> {img_path_try2} (cam={cam_prefix})"
                )
            img_path_try = img_path_try2

        src = cv2.imread(img_path_try)

        # 非强制模式下：若第一次读取失败，再尝试重写一次
        if src is None and (not args.disable_img_path_rewrite) and (img_path_try == img_path_raw):
            img_path_try2, cam_prefix = resolve_readable_img_path(
                img_path_raw, DEFAULT_DATE_ROOT_MAP
            )
            if args.debug:
                print(
                    f"[INFO] rewrite img_path: {img_path_raw} -> {img_path_try2} (cam={cam_prefix})"
                )
            img_path_try = img_path_try2
            src = cv2.imread(img_path_try)
        if src is None:
            if args.debug:
                print(f"[WARN] read failed: {img_path_try}")
            return None

        dst = cv2.remap(
            src,
            mapx,
            mapy,
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        )

        out_img_path = os.path.join(args.output_images_dir, default_out_img_name(task_idx, img_path))
        cv2.imwrite(out_img_path, dst)

        # annotations/cali 对齐追加
        ann = annotations[idx] if annotations else []
        cal = calibrations[idx] if calibrations else {}
        ann_new = copy.deepcopy(ann)

        # 同步标注里所有图像平面 2D 字段（只要字段存在就 remap）
        # 并加入过滤：若“重建 3D 框”投影到 cam13 后 8 个角点全部在图外，则丢弃该目标（不写入 json）。
        # ann_new 是 list[dict]
        kept_anns = []
        for a in ann_new or []:
            if not isinstance(a, dict):
                continue

            corners2d_new = None
            bbox2d_new = None

            corners3d_cam = reconstruct_3d_corners_from_annotation(a)
            pts2_cam13 = None
            if corners3d_cam is not None:
                pts2_cam13 = project_points_cam13_tunable(
                    corners3d_cam,
                    distortion_source="cam13",
                    k_override=k_vis,
                    view_rot=r_vis,
                )
                if pts2_cam13 is not None and pts2_cam13.shape == (8, 2):
                    xs = pts2_cam13[:, 0]
                    ys = pts2_cam13[:, 1]
                    within = (
                        (xs >= 0)
                        & (xs <= (SIZE13[0] - 1))
                        & (ys >= 0)
                        & (ys <= (SIZE13[1] - 1))
                    )
                    within_cnt = int(np.sum(within))
                    # 8 个角点全部在图外：丢弃该 3D/2D 目标
                    if within_cnt == 0:
                        continue
                    bbox2d_new = make_bbox2d_from_corners2d(pts2_cam13)
                    if bbox2d_new is None:
                        continue

            # 只保留“3D 重建 + 投影到 cam13 成功”的目标；
            # 否则 bbox2d 可能来自 2D remap fallback，会出现 bbox2d 有但 3D 框没画出来的情况。
            if bbox2d_new is None:
                continue

            # remap corners2d（bbox2d 基于重建投影优先，remap corners2d 用于可视化/其它字段）
            if "corners2d" in a and a.get("corners2d") is not None:
                corners2d_new = remap_corners2d(
                    a["corners2d"],
                    inv_dst_x=inv_dst_x,
                    inv_dst_y=inv_dst_y,
                    mapx=mapx,
                    mapy=mapy,
                )
                a["corners2d"] = corners2d_new

            a["bbox2d"] = bbox2d_new

            kept_anns.append(a)

        ann_new = kept_anns

        cal_new = copy.deepcopy(cal) if isinstance(cal, dict) else {}
        # 更新到 cam13 的内参/畸变（尽量覆盖字段）
        if cal_new:
            cal_new["K"] = k_vis.tolist()
            cal_new["D"] = D13.tolist()
            # 与 fix_vis_un 的提取逻辑一致
            cal_new["width"] = int(SIZE13[0])
            cal_new["height"] = int(SIZE13[1])
            # 若存在 P，则也更新（P 中只用 K 的近似形式）
            if "P" in cal_new and isinstance(cal_new["P"], list):
                fx = float(k_vis[0, 0])
                fy = float(k_vis[1, 1])
                cx = float(k_vis[0, 2])
                cy = float(k_vis[1, 2])
                cal_new["P"] = [
                    fx,
                    0.0,
                    cx,
                    0.0,
                    0.0,
                    fy,
                    cy,
                    0.0,
                    0.0,
                    0.0,
                    1.0,
                    0.0,
                ]
            cal_new["camera_type"] = "pinhole_camera"
            # 记录虚拟视角参数（不影响下游使用；方便溯源/汇报）
            cal_new["virtual_view"] = {
                "yaw_deg": float(args.yaw_deg),
                "pitch_deg": float(args.pitch_deg),
                "roll_deg": float(args.roll_deg),
                "cx_offset": float(args.cx_offset),
                "cy_offset": float(args.cy_offset),
                "focal_scale": float(args.focal_scale),
                "R": r_vis.astype(np.float32).tolist(),
            }

        return out_img_path, ann_new, cal_new

    # 遍历并 remap 图像。先固定任务顺序，再并行处理，最后按任务顺序写回 JSON。
    tasks = [
        (task_idx, idx)
        for task_idx, idx in enumerate(range(total))
        if filter_keep_cam0(images[idx], args.keep_cam_keyword)
    ]
    workers = max(1, int(args.workers or 1))
    if workers == 1:
        results = [process_one_item(task) for task in tasks]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(process_one_item, tasks))

    kept = 0
    for item in results:
        if item is None:
            continue
        out_img_path, ann_new, cal_new = item
        out["images"].append(out_img_path)
        out["annotations"].append(ann_new)
        out["calibrations"].append(cal_new)
        if "is_labeled_3d" in out and isinstance(out["is_labeled_3d"], list):
            out["is_labeled_3d"].append(True)
        out["total_frames"] += 1
        kept += 1

        if args.debug and kept % 10 == 0:
            print(f"[INFO] kept={kept}")

    write_json(out, args.output_json_path)
    print(f"[OK] kept={kept}")
    print(f"[OK] out_images_dir={args.output_images_dir}")
    print(f"[OK] out_json={args.output_json_path}")


if __name__ == "__main__":
    main()
