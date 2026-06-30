
# # 鱼眼：
# # !/usr/bin/env python3
# # -*- coding: utf-8 -*-
# """
# 3D/2D 可视化（支持针孔相机和鱼眼相机）
# - 自动识别相机类型并采用正确的投影模型
# - 支持去畸变选项
# - 提供详细的调试信息
# """

# import os, json, argparse
# from pathlib import Path
# from collections import defaultdict, Counter
# import numpy as np
# import cv2
# import mmcv


# # ------------ IO / 工具函数 ------------
# def safe_mkdir(p):
#     """创建目录，如果已存在则忽略"""
#     Path(p).mkdir(parents=True, exist_ok=True)


# def load_dataset(json_path):
#     """加载数据集JSON文件"""
#     with open(json_path, "r", encoding="utf-8") as f:
#         d = json.load(f)
#     return d, d.get("images", []), d.get("annotations", []), d.get("calibrations", [])


# def clip_bbox(b, W, H):
#     """裁剪边界框到图像范围内"""
#     x1, y1, x2, y2 = map(float, b)
#     x1 = max(0, min(x1, W - 1))
#     y1 = max(0, min(y1, H - 1))
#     x2 = max(0, min(x2, W - 1))
#     y2 = max(0, min(y2, H - 1))
#     if x2 <= x1:
#         x2 = x1 + 1
#     if y2 <= y1:
#         y2 = y1 + 1
#     return [int(x1), int(y1), int(x2), int(y2)]


# def get_camera_type_from_cal(cal):
#     """从校准信息中获取相机类型"""
#     if isinstance(cal, dict):
#         # 优先从calibrations中获取相机类型
#         cam_type = cal.get("camera_type", "")
#         if cam_type:
#             return cam_type

#         # 如果没有显式指定，尝试从D参数长度推断
#         D = cal.get("D", [])
#         if len(D) == 4:
#             # 4个参数通常是鱼眼相机
#             return "fisheye_camera"
#         elif len(D) >= 5:
#             # 5个或更多参数通常是针孔相机
#             return "pinhole_camera"

#     # 默认返回针孔相机
#     return "pinhole_camera"


# def undistort_image_fisheye(img, K, D, balance=0.0):
#     """鱼眼相机去畸变"""
#     h, w = img.shape[:2]
#     K = np.asarray(K, np.float32)
#     D = np.asarray(D, np.float32).reshape(-1)

#     # 确保D参数有4个值
#     if len(D) < 4:
#         D = np.append(D, [0.0] * (4 - len(D)))
#     elif len(D) > 4:
#         D = D[:4]

#     # 计算鱼眼相机的新内参矩阵
#     newK = cv2.fisheye.estimateNewCameraMatrixForUndistortRectify(
#         K, D, (w, h), np.eye(3), balance=balance
#     )

#     # 鱼眼相机去畸变
#     map1, map2 = cv2.fisheye.initUndistortRectifyMap(
#         K, D, np.eye(3), newK, (w, h), cv2.CV_16SC2
#     )
#     undist = cv2.remap(img, map1, map2, interpolation=cv2.INTER_LINEAR)

#     return undist, newK


# def undistort_image_pinhole(img, K, D, balance=0.0):
#     """针孔相机去畸变"""
#     h, w = img.shape[:2]
#     K = np.asarray(K, np.float32)
#     D = np.asarray(D, np.float32).reshape(-1)

#     # 计算新内参矩阵
#     newK, roi = cv2.getOptimalNewCameraMatrix(
#         K, D, (w, h), balance, (w, h), centerPrincipalPoint=False
#     )

#     # 针孔相机去畸变
#     undist = cv2.undistort(img, K, D, None, newK)

#     return undist, newK


# def undistort_image(img, K, D, camera_type="pinhole_camera", balance=0.0):
#     """通用去畸变函数，根据相机类型选择相应方法"""
#     if camera_type == "fisheye_camera":
#         return undistort_image_fisheye(img, K, D, balance)
#     else:
#         return undistort_image_pinhole(img, K, D, balance)


# def project_points_fisheye(pts_cam, K, D=None):
#     """鱼眼相机投影"""
#     pts_cam = np.asarray(pts_cam, dtype=np.float32)
#     if pts_cam.ndim != 2 or pts_cam.shape[1] != 3:
#         return None
#     if np.any(pts_cam[:, 2] <= 0):
#         return None

#     # 防止除零
#     pts_cam[:, 2] = np.maximum(pts_cam[:, 2], 1e-3)

#     K = np.asarray(K, np.float32)

#     # 处理畸变参数
#     if D is None or len(D) == 0:
#         D_use = np.zeros(4, dtype=np.float32)
#     else:
#         D_use = np.asarray(D, np.float32).reshape(-1)
#         # 鱼眼相机只需要前4个参数
#         if len(D_use) < 4:
#             D_use = np.append(D_use, np.zeros(4 - len(D_use), dtype=np.float32))
#         elif len(D_use) > 4:
#             D_use = D_use[:4]

#     try:
#         # 鱼眼相机投影
#         pts_cam_reshaped = pts_cam.reshape(-1, 1, 3)
#         imgpts, _ = cv2.fisheye.projectPoints(
#             pts_cam_reshaped,
#             np.zeros(3, dtype=np.float32),
#             np.zeros(3, dtype=np.float32),
#             K,
#             D_use
#         )
#     except Exception as e:
#         print(f"[WARN] 鱼眼投影失败: {e}")
#         return None

#     uv = imgpts.reshape(-1, 2)
#     if not np.isfinite(uv).all():
#         return None

#     return uv.astype(int)


# def project_points_pinhole(pts_cam, K, D=None):
#     """针孔相机投影"""
#     pts_cam = np.asarray(pts_cam, dtype=np.float32)
#     if pts_cam.ndim != 2 or pts_cam.shape[1] != 3:
#         return None
#     if np.any(pts_cam[:, 2] <= 0):
#         return None

#     # 防止除零
#     pts_cam[:, 2] = np.maximum(pts_cam[:, 2], 1e-3)

#     K = np.asarray(K, np.float32)

#     # 处理畸变参数
#     if D is None or len(D) == 0:
#         D_use = None
#     else:
#         D_use = np.asarray(D, np.float32).reshape(-1)

#     try:
#         # 针孔相机投影
#         imgpts, _ = cv2.projectPoints(
#             pts_cam,
#             np.zeros(3, dtype=np.float32),
#             np.zeros(3, dtype=np.float32),
#             K,
#             D_use
#         )
#     except Exception as e:
#         print(f"[WARN] 针孔投影失败: {e}")
#         return None

#     uv = imgpts.reshape(-1, 2)
#     if not np.isfinite(uv).all():
#         return None

#     return uv.astype(int)


# def project_points_cam(pts_cam, K, D=None, camera_type="pinhole_camera"):
#     """通用投影函数，根据相机类型选择相应方法"""
#     if camera_type == "fisheye_camera":
#         return project_points_fisheye(pts_cam, K, D)
#     else:
#         return project_points_pinhole(pts_cam, K, D)


# def draw_edges(img, pts2, color=(0, 255, 0), thickness=2):
#     """绘制3D框的边"""
#     pts2 = np.asarray(pts2, dtype=np.int32)
#     if pts2.shape != (8, 2):
#         return

#     # 定义12条边
#     edges = [
#         (0, 1), (1, 2), (2, 3), (3, 0),  # 底面
#         (4, 5), (5, 6), (6, 7), (7, 4),  # 顶面
#         (0, 4), (1, 5), (2, 6), (3, 7)  # 侧面
#     ]

#     # 使用稍暗的颜色
#     dark_color = tuple(int(c * 0.7) for c in color)

#     for i, j in edges:
#         cv2.line(img, tuple(pts2[i]), tuple(pts2[j]), dark_color, thickness)

#     # 绘制角点
#     for i in range(8):
#         cv2.circle(img, (int(pts2[i, 0]), int(pts2[i, 1])), 3, color, -1)


# def quat_xyzw_to_rotmat(quat):
#     """
#     quat: [qx, qy, qz, qw]（与 scipy Rotation.as_quat() 输出顺序一致）
#     return: 3x3 旋转矩阵（float32）
#     """
#     q = np.asarray(quat, dtype=np.float64).reshape(-1)
#     if q.shape[0] != 4 or not np.isfinite(q).all():
#         return None
#     qx, qy, qz, qw = q
#     n = np.sqrt(qx * qx + qy * qy + qz * qz + qw * qw) + 1e-12
#     qx, qy, qz, qw = qx / n, qy / n, qz / n, qw / n

#     xx, yy, zz = qx * qx, qy * qy, qz * qz
#     xy, xz, yz = qx * qy, qx * qz, qy * qz
#     wx, wy, wz = qw * qx, qw * qy, qw * qz

#     rot = np.array(
#         [
#             [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)],
#             [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)],
#             [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)],
#         ],
#         dtype=np.float32,
#     )
#     return rot


# def reconstruct_3d_box_from_annotation(ann):
#     """从标注信息重建3D框"""
#     # xyz/whl 必须；旋转优先使用 rot_cam_quat，其次使用 theta（兼容旧数据）
#     if not all(k in ann for k in ("xyz", "whl")):
#         return None

#     try:
#         x, y, z = map(float, ann["xyz"])
#         w, h, l = map(float, ann["whl"])  # 注意：whl顺序是width, height, length

#         # 构建局部坐标系下的8个角点
#         # 注意：这里假设长度方向是x，宽度方向是z，高度方向是y
#         corners_local = np.array([
#             [-l / 2, -h / 2, -w / 2],  # 左后下
#             [-l / 2, -h / 2, +w / 2],  # 右后下
#             [-l / 2, +h / 2, +w / 2],  # 右后上
#             [-l / 2, +h / 2, -w / 2],  # 左后上
#             [+l / 2, -h / 2, -w / 2],  # 左前下
#             [+l / 2, -h / 2, +w / 2],  # 右前下
#             [+l / 2, +h / 2, +w / 2],  # 右前上
#             [+l / 2, +h / 2, -w / 2],  # 左前上
#         ], dtype=np.float32)

#         # 优先使用 rot_cam_quat（xyzw）旋转
#         if "rot_cam_quat" in ann and ann["rot_cam_quat"] is not None:
#             rot = quat_xyzw_to_rotmat(ann["rot_cam_quat"])
#             if rot is not None:
#                 # 旋转并平移到世界/相机坐标
#                 corners_world = corners_local @ rot.T + np.array(
#                     [x, y, z], dtype=np.float32
#                 )
#                 return corners_world

#         # 回退：使用 theta（绕 y 轴旋转）
#         if "theta" not in ann or ann["theta"] is None:
#             return None
#         theta = float(ann["theta"])
#         c, s = np.cos(theta), np.sin(theta)
#         Ry = np.array(
#             [
#                 [c, 0, s],
#                 [0, 1, 0],
#                 [-s, 0, c],
#             ],
#             dtype=np.float32,
#         )

#         # 旋转并平移到世界坐标
#         corners_world = corners_local @ Ry.T + np.array(
#             [x, y, z], dtype=np.float32
#         )

#         return corners_world
#     except Exception as e:
#         print(f"[WARN] 重建3D框失败: {e}")
#         return None


# # ------------ 虚拟视角支持（与 cr_cam13_img_json.py 输出对齐） ------------
# def apply_virtual_view_rotation(corners_cam, cal, enabled: bool):
#     """
#     若 calibration 中包含 virtual_view.R，则对 3D 角点应用同一旋转，以匹配“虚拟相机视角”。

#     约定：cr_cam13_img_json.py 中对 3D 点采用 row-vector 右乘 R：pts' = pts @ R
#     因此这里对 corners_cam 使用相同操作。
#     """
#     if not enabled:
#         return corners_cam
#     if corners_cam is None:
#         return None
#     if not isinstance(cal, dict):
#         return corners_cam
#     vv = cal.get("virtual_view", None)
#     if not isinstance(vv, dict):
#         return corners_cam
#     R = vv.get("R", None)
#     if R is None:
#         return corners_cam
#     try:
#         r = np.asarray(R, dtype=np.float32).reshape(3, 3)
#         pts = np.asarray(corners_cam, dtype=np.float32).reshape(-1, 3)
#         if pts.shape[0] != 8:
#             return corners_cam
#         pts2 = pts @ r
#         if not np.isfinite(pts2).all():
#             return corners_cam
#         return pts2
#     except Exception:
#         return corners_cam


# # ------------ 可视化类 ------------
# class Visualizer:
#     """可视化类，支持针孔和鱼眼相机"""

#     # 类别颜色映射
#     COLORS = {
#         'car': (0, 0, 255),  # 红色
#         'truck': (0, 255, 0),  # 绿色
#         'bus': (255, 0, 0),  # 蓝色
#         'pedestrian': (0, 255, 255),  # 黄色
#         'bicycle': (255, 0, 255),  # 紫色
#         'motorcycle': (255, 165, 0),  # 橙色
#         'traffic_cone': (128, 0, 128),  # 紫色
#         'unknown': (128, 128, 128)  # 灰色
#     }

#     def __init__(self, out_dir, undistort=False, balance=0.0, debug=False, use_virtual_view=False):
#         """
#         初始化可视化器

#         Args:
#             out_dir: 输出目录
#             undistort: 是否进行去畸变
#             balance: 去畸变平衡参数 (0.0-1.0)
#             debug: 是否输出调试信息
#         """
#         self.out_dir = out_dir
#         self.undistort = undistort
#         self.balance = balance
#         self.debug = debug
#         self.use_virtual_view = bool(use_virtual_view)

#         safe_mkdir(out_dir)

#         # 统计信息
#         self.stats = {
#             'total_processed': 0,
#             'success_count': 0,
#             'failed_count': 0,
#             'camera_types': Counter(),
#             'projection_methods': Counter()
#         }

#         if debug:
#             print(
#                 f"[INFO] 初始化可视化器: undistort={undistort}, balance={balance}, "
#                 f"use_virtual_view={self.use_virtual_view}"
#             )

#     def _extract_calibration(self, cal):
#         """
#         从校准信息中提取相机参数

#         Returns:
#             K: 内参矩阵
#             D: 畸变系数
#             camera_type: 相机类型
#             width: 图像宽度
#             height: 图像高度
#         """
#         if not isinstance(cal, dict):
#             print(f"[WARN] 无效的校准信息: {cal}")
#             return None, None, "pinhole_camera", None, None

#         # 获取相机类型
#         camera_type = get_camera_type_from_cal(cal)

#         # 提取内参矩阵K
#         K = None
#         if 'K' in cal and cal['K'] is not None:
#             K = np.array(cal['K'], dtype=np.float32)
#         elif 'P' in cal and isinstance(cal['P'], list) and len(cal['P']) == 12:
#             P = np.array(cal['P'], dtype=np.float32).reshape(3, 4)
#             K = P[:, :3]

#         # 提取畸变系数D
#         D = cal.get('D', [])
#         if D is None:
#             D = []

#         # 图像尺寸
#         width = cal.get('width', None)
#         height = cal.get('height', None)

#         # 如果没有有效的K，使用默认值
#         if K is None:
#             if width and height:
#                 cx = width / 2
#                 cy = height / 2
#                 fx = fy = min(width, height) * 0.8
#                 K = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1]], dtype=np.float32)
#             else:
#                 K = np.array([[700, 0, 600], [0, 700, 360], [0, 0, 1]], dtype=np.float32)

#         return K, D, camera_type, width, height

#     def analyze_dataset(self, images, annotations, calibrations):
#         """分析数据集"""
#         print("\n" + "=" * 60)
#         print("数据集分析")
#         print("=" * 60)

#         n_images = len(images)
#         n_annotations = len(annotations)
#         n_calibrations = len(calibrations)

#         print(f"图像数量: {n_images}")
#         print(f"标注数量: {n_annotations}")
#         print(f"校准信息数量: {n_calibrations}")

#         if n_images != n_annotations or n_images != n_calibrations:
#             print(f"[WARN] 数量不匹配: images={n_images}, annotations={n_annotations}, calibrations={n_calibrations}")
#             n = min(n_images, n_annotations, n_calibrations)
#             print(f"将以最小数量 {n} 进行处理")
#         else:
#             n = n_images

#         # 统计相机类型
#         cam_types = Counter()
#         for cal in calibrations[:n]:
#             _, _, camera_type, _, _ = self._extract_calibration(cal)
#             cam_types[camera_type] += 1

#         print(f"\n相机类型分布:")
#         for cam_type, count in cam_types.items():
#             print(f"  {cam_type}: {count} ({count / n * 100:.1f}%)")

#         # 统计标注类别
#         class_dist = Counter()
#         total_objs = 0
#         for anns in annotations[:n]:
#             if anns:
#                 for ann in anns:
#                     class_name = ann.get('category_name', 'unknown')
#                     class_dist[class_name] += 1
#                     total_objs += 1

#         print(f"\n标注类别分布 (共 {total_objs} 个对象):")
#         for class_name, count in class_dist.most_common():
#             print(f"  {class_name}: {count} ({count / total_objs * 100:.1f}%)")

#         # 统计每张图像的标注数量
#         ann_counts = [len(anns) for anns in annotations[:n] if anns]
#         if ann_counts:
#             print(f"\n每图标注数量统计:")
#             print(f"  平均: {np.mean(ann_counts):.1f}")
#             print(f"  最小: {np.min(ann_counts)}")
#             print(f"  最大: {np.max(ann_counts)}")
#             print(f"  中位数: {np.median(ann_counts)}")

#         return n

#     def visualize_one(self, idx, img_path, anns, cal):
#         """可视化单个样本"""
#         # 检查图像是否存在
#         if not os.path.exists(img_path):
#             if self.debug:
#                 print(f"[DEBUG] 图像不存在: {img_path}")
#             self.stats['failed_count'] += 1
#             return False, None

#         # 检查标注是否为空
#         if not anns:
#             if self.debug:
#                 print(f"[DEBUG] 样本 {idx} 没有标注")
#             self.stats['failed_count'] += 1
#             return False, None

#         # 加载图像
#         img = mmcv.imread(img_path)
#         if img is None:
#             if self.debug:
#                 print(f"[DEBUG] 无法加载图像: {img_path}")
#             self.stats['failed_count'] += 1
#             return False, None

#         # 提取相机参数
#         K, D, camera_type, cal_width, cal_height = self._extract_calibration(cal)
#         if K is None:
#             if self.debug:
#                 print(f"[DEBUG] 样本 {idx} 无效的相机参数")
#             self.stats['failed_count'] += 1
#             return False, None

#         # 更新统计
#         self.stats['camera_types'][camera_type] += 1
#         self.stats['total_processed'] += 1

#         # 获取图像尺寸
#         H, W = img.shape[:2]

#         # 检查校准尺寸与图像尺寸是否匹配
#         if cal_width and cal_height and (cal_width != W or cal_height != H):
#             if self.debug:
#                 print(f"[DEBUG] 尺寸不匹配: 校准({cal_width}x{cal_height}) vs 图像({W}x{H})")

#         # 去畸变处理
#         undist_ok = False
#         if self.undistort:
#             try:
#                 if self.debug:
#                     print(f"[DEBUG] 对 {camera_type} 进行去畸变")

#                 img, K = undistort_image(img, K, D, camera_type, self.balance)
#                 H, W = img.shape[:2]
#                 undist_ok = True

#                 if self.debug:
#                     print(f"[DEBUG] 去畸变成功，新尺寸: {W}x{H}")
#             except Exception as e:
#                 print(f"[WARN] 样本 {idx} 去畸变失败 ({camera_type}): {e}")

#         # 创建信息面板
#         panel = np.zeros((80, W, 3), dtype=np.uint8)
#         info_text = f"Sample {idx} | Objects: {len(anns)} | Camera: {camera_type}"
#         if self.undistort:
#             info_text += " | Undistorted" if undist_ok else " | Undistort failed"

#         cv2.putText(panel, info_text, (10, 30),
#                     cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)

#         # 绘制每个标注
#         for ann_idx, ann in enumerate(anns):
#             category = ann.get('category_name', 'unknown')
#             color = self.COLORS.get(category, self.COLORS['unknown'])

#             # 绘制2D边界框
#             if "bbox2d" in ann:
#                 x1, y1, x2, y2 = clip_bbox(ann["bbox2d"], W, H)
#                 cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)

#                 # 在框上方显示类别和ID
#                 label = f"{category}"
#                 cv2.putText(img, label, (x1, max(y1 - 5, 10)),
#                             cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)

#             # 尝试多种方法绘制3D框
#             projection_method = "none"

#             # # 方法A: 如果有corners_cam且已去畸变，使用corners_cam + 新K
#             # if undist_ok and "corners_cam" in ann:
#             #     pts2 = project_points_cam(
#             #         ann["corners_cam"], K, D=None, camera_type=camera_type
#             #     )
#             #     if pts2 is not None and pts2.shape == (8, 2):
#             #         draw_edges(img, pts2, color, thickness=2)
#             #         projection_method = "corners_cam_undistorted"

#             # # 方法B: 如果有corners2d，直接使用
#             # if projection_method == "none" and "corners2d" in ann:
#             #     try:
#             #         pts2 = np.asarray(ann["corners2d"], dtype=np.float32)
#             #         if pts2.shape == (8, 2) and np.isfinite(pts2).all():
#             #             # 检查点是否在合理范围内
#             #             if np.all((pts2[:, 0] >= -W * 4) & (pts2[:, 0] <= W * 4) &
#             #                       (pts2[:, 1] >= -H * 4) & (pts2[:, 1] <= H * 4)):
#             #                 draw_edges(img, pts2, (255, 0, 0), thickness=2)  # 红色表示直接使用corners2d
#             #                 projection_method = "corners2d_direct"
#             #     except Exception as e:
#             #         if self.debug:
#             #             print(f"[DEBUG] 使用corners2d失败: {e}")

#             # 方法C: 重建3D框并投影
#             if projection_method == "none":
#                 corners_cam = reconstruct_3d_box_from_annotation(ann)
#                 if corners_cam is not None:
#                     # 若数据是“虚拟视角生成”的（例如 pitch 调整），这里需要同步旋转 3D 框
#                     corners_cam = apply_virtual_view_rotation(
#                         corners_cam, cal, enabled=self.use_virtual_view
#                     )
#                     # 根据是否去畸变选择D参数
#                     D_for_proj = None if undist_ok else D

#                     pts2 = project_points_cam(
#                         corners_cam, K, D_for_proj, camera_type
#                     )

#                     if pts2 is not None and pts2.shape == (8, 2):
#                         # 检查点是否在合理范围内
#                         if np.all((pts2[:, 0] >= -W * 4) & (pts2[:, 0] <= W * 4) &
#                                   (pts2[:, 1] >= -H * 4) & (pts2[:, 1] <= H * 4)):
#                             draw_edges(img, pts2, (0, 255, 0), thickness=2)  # 绿色表示重建投影
#                             projection_method = "reconstructed"

#             # 更新投影方法统计
#             if projection_method != "none":
#                 self.stats['projection_methods'][projection_method] += 1
#             else:
#                 if self.debug:
#                     print(f"[DEBUG] 样本 {idx} 对象 {ann_idx} 所有投影方法都失败")

#         # 合并面板和图像
#         out_img = np.vstack([panel, img])

#         # 保存结果
#         out_path = os.path.join(self.out_dir, f"sample_{idx:06d}.jpg")
#         mmcv.imwrite(out_img, out_path)

#         self.stats['success_count'] += 1
#         return True, out_path

#     def create_gallery(self, image_paths):
#         """创建HTML图库"""
#         html_content = [
#             "<!DOCTYPE html>",
#             "<html>",
#             "<head>",
#             "<meta charset='utf-8'>",
#             "<title>3D/2D 可视化结果</title>",
#             "<style>",
#             "body { font-family: Arial, sans-serif; margin: 20px; background: #f5f5f5; }",
#             "h1 { color: #333; }",
#             ".stats { background: white; padding: 15px; border-radius: 5px; margin-bottom: 20px; box-shadow: 0 2px 5px rgba(0,0,0,0.1); }",
#             ".grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(400px, 1fr)); gap: 20px; }",
#             ".card { background: white; border-radius: 5px; overflow: hidden; box-shadow: 0 2px 5px rgba(0,0,0,0.1); transition: transform 0.2s; }",
#             ".card:hover { transform: translateY(-5px); }",
#             ".card img { width: 100%; height: auto; display: block; }",
#             ".card .info { padding: 10px; font-size: 12px; color: #666; }",
#             "</style>",
#             "</head>",
#             "<body>",
#             f"<h1>3D/2D 可视化结果 ({len(image_paths)} 张)</h1>",
#         ]

#         # 添加统计信息
#         html_content.append("<div class='stats'>")
#         html_content.append(f"<p><strong>处理统计:</strong></p>")
#         html_content.append(f"<p>成功处理: {self.stats['success_count']}</p>")
#         html_content.append(f"<p>失败处理: {self.stats['failed_count']}</p>")
#         html_content.append(f"<p>总计: {self.stats['total_processed']}</p>")

#         if self.stats['camera_types']:
#             html_content.append("<p><strong>相机类型分布:</strong></p>")
#             for cam_type, count in self.stats['camera_types'].items():
#                 html_content.append(f"<p>{cam_type}: {count}</p>")

#         if self.stats['projection_methods']:
#             html_content.append("<p><strong>投影方法分布:</strong></p>")
#             for method, count in self.stats['projection_methods'].items():
#                 html_content.append(f"<p>{method}: {count}</p>")

#         html_content.append("</div>")

#         # 添加说明
#         html_content.append("<div class='stats'>")
#         html_content.append("<p><strong>图例说明:</strong></p>")
#         html_content.append("<p>• <span style='color:red'>红色</span>: 直接使用corners2d</p>")
#         html_content.append("<p>• <span style='color:green'>绿色</span>: 重建3D框并投影</p>")
#         html_content.append("<p>• <span style='color:blue'>蓝色</span>: 类别边界框</p>")
#         if self.undistort:
#             html_content.append("<p>• 图像已去畸变处理</p>")
#         html_content.append("</div>")

#         # 添加图片网格
#         html_content.append("<div class='grid'>")

#         for img_path in image_paths:
#             img_name = os.path.basename(img_path)
#             html_content.append(f"""
#             <div class='card'>
#                 <img src='{img_name}' alt='{img_name}'>
#                 <div class='info'>{img_name}</div>
#             </div>
#             """)

#         html_content.append("</div>")
#         html_content.append("</body>")
#         html_content.append("</html>")

#         # 写入HTML文件
#         out_html = os.path.join(self.out_dir, "visualization_gallery.html")
#         with open(out_html, "w", encoding="utf-8") as f:
#             f.write("\n".join(html_content))

#         print(f"[INFO] 已创建图库: {out_html}")
#         return out_html

#     def print_stats(self):
#         """打印统计信息"""
#         print("\n" + "=" * 60)
#         print("处理统计")
#         print("=" * 60)
#         print(f"总处理样本: {self.stats['total_processed']}")
#         print(f"成功: {self.stats['success_count']}")
#         print(f"失败: {self.stats['failed_count']}")

#         if self.stats['success_count'] > 0:
#             success_rate = self.stats['success_count'] / self.stats['total_processed'] * 100
#             print(f"成功率: {success_rate:.1f}%")

#         if self.stats['camera_types']:
#             print("\n相机类型:")
#             for cam_type, count in self.stats['camera_types'].items():
#                 print(f"  {cam_type}: {count}")

#         if self.stats['projection_methods']:
#             print("\n投影方法:")
#             for method, count in self.stats['projection_methods'].items():
#                 print(f"  {method}: {count}")


# # ------------ 命令行接口 ------------
# def parse_args():
#     """解析命令行参数"""
#     parser = argparse.ArgumentParser(description="3D/2D 可视化（支持针孔和鱼眼相机）")

#     parser.add_argument(
#         "--data_path",
#         required=True,
#         help="数据集JSON文件路径（包含images/annotations/calibrations）"
#     )

#     parser.add_argument(
#         "--output_dir",
#         default="./vis_output1_251125_undistort",
#         help="输出目录路径"
#     )

#     parser.add_argument(
#         "--max_samples",
#         type=int,
#         default=1700,
#         help="最大处理样本数"
#     )

#     parser.add_argument(
#         "--undistort",
#         action="store_true",
#         help="启用图像去畸变"
#     )

#     parser.add_argument(
#         "--balance",
#         type=float,
#         default=0.0,
#         help="去畸变平衡参数 (0.0-1.0)"
#     )

#     parser.add_argument(
#         "--start_idx",
#         type=int,
#         default=0,
#         help="起始样本索引"
#     )

#     parser.add_argument(
#         "--debug",
#         action="store_true",
#         help="启用调试模式，输出详细信息"
#     )
#     parser.add_argument(
#         "--use_virtual_view",
#         action="store_true",
#         help="启用 virtual_view.R：对 3D 框应用虚拟视角旋转（用于 cr_cam13_img_json.py 生成的 json）",
#     )

#     return parser.parse_args()


# # ------------ 主函数 ------------
# def main():
#     """主函数"""
#     args = parse_args()

#     # 检查输入文件
#     if not os.path.exists(args.data_path):
#         print(f"[ERROR] 数据文件不存在: {args.data_path}")
#         return

#     # 创建输出目录
#     safe_mkdir(args.output_dir)

#     # 加载数据集
#     print(f"[INFO] 加载数据集: {args.data_path}")
#     data, images, annotations, calibrations = load_dataset(args.data_path)

#     if not images:
#         print("[ERROR] 数据集中没有图像")
#         return

#     if not annotations:
#         print("[ERROR] 数据集中没有标注")
#         return

#     if not calibrations:
#         print("[ERROR] 数据集中没有校准信息")
#         return

#     # 创建可视化器
#     viz = Visualizer(
#         args.output_dir,
#         undistort=args.undistort,
#         balance=args.balance,
#         debug=args.debug,
#         use_virtual_view=args.use_virtual_view,
#     )

#     # 分析数据集
#     n = viz.analyze_dataset(images, annotations, calibrations)

#     # 限制处理数量
#     end_idx = min(args.start_idx + args.max_samples, n)
#     print(f"\n[INFO] 处理样本范围: {args.start_idx} 到 {end_idx - 1}")

#     # 处理每个样本
#     saved_paths = []

#     # 只保留 cam8
#     # 注意：Python 中 ("cam8") 不是元组，是字符串；需要 ("cam8",) 或 ["cam8"] 才能正确按“整段cam名”筛选
#     # keep_cams = ("cam10","cam8","cam9","cam11")
#     keep_cams = ("cam13")
#     for idx in range(args.start_idx, end_idx):
#         img_path = images[idx]

#         p = str(img_path).lower()
#         if not any(k in p for k in keep_cams):
#             continue

#         anns = annotations[idx]
#         cal = calibrations[idx]

#         if idx % 10 == 0:
#             print(f"[INFO] 处理进度: {idx}/{end_idx - 1}")

#         success, out_path = viz.visualize_one(idx, img_path, anns, cal)

#         if success:
#             saved_paths.append(out_path)

#     # 打印统计信息
#     viz.print_stats()

#     # 创建图库
#     if saved_paths:
#         viz.create_gallery(saved_paths)
#         print(f"\n[SUCCESS] 可视化完成! 结果保存在: {args.output_dir}")
#         print(f"请用浏览器打开: {os.path.join(args.output_dir, 'visualization_gallery.html')}")
#     else:
#         print("\n[WARNING] 没有成功处理的样本")


# if __name__ == "__main__":
#     main()




# 鱼眼：
# !/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
3D/2D 可视化（支持针孔相机和鱼眼相机）
- 自动识别相机类型并采用正确的投影模型
- 支持去畸变选项
- 提供详细的调试信息
"""

import os, json, argparse
from pathlib import Path
from collections import defaultdict, Counter
import numpy as np
import cv2
import mmcv


# ------------ IO / 工具函数 ------------
def safe_mkdir(p):
    """创建目录，如果已存在则忽略"""
    Path(p).mkdir(parents=True, exist_ok=True)


def load_dataset(json_path):
    """加载数据集JSON文件"""
    with open(json_path, "r", encoding="utf-8") as f:
        d = json.load(f)
    return d, d.get("images", []), d.get("annotations", []), d.get("calibrations", [])


def clip_bbox(b, W, H):
    """裁剪边界框到图像范围内"""
    x1, y1, x2, y2 = map(float, b)
    x1 = max(0, min(x1, W - 1))
    y1 = max(0, min(y1, H - 1))
    x2 = max(0, min(x2, W - 1))
    y2 = max(0, min(y2, H - 1))
    if x2 <= x1:
        x2 = x1 + 1
    if y2 <= y1:
        y2 = y1 + 1
    return [int(x1), int(y1), int(x2), int(y2)]


def get_camera_type_from_cal(cal):
    """从校准信息中获取相机类型"""
    if isinstance(cal, dict):
        # 优先从calibrations中获取相机类型
        cam_type = cal.get("camera_type", "")
        if cam_type:
            return cam_type

        # 如果没有显式指定，尝试从D参数长度推断
        D = cal.get("D", [])
        if len(D) == 4:
            # 4个参数通常是鱼眼相机
            return "fisheye_camera"
        elif len(D) >= 5:
            # 5个或更多参数通常是针孔相机
            return "pinhole_camera"

    # 默认返回针孔相机
    return "pinhole_camera"


def undistort_image_fisheye(img, K, D, balance=0.0):
    """鱼眼相机去畸变"""
    h, w = img.shape[:2]
    K = np.asarray(K, np.float32)
    D = np.asarray(D, np.float32).reshape(-1)

    # 确保D参数有4个值
    if len(D) < 4:
        D = np.append(D, [0.0] * (4 - len(D)))
    elif len(D) > 4:
        D = D[:4]

    # 计算鱼眼相机的新内参矩阵
    newK = cv2.fisheye.estimateNewCameraMatrixForUndistortRectify(
        K, D, (w, h), np.eye(3), balance=balance
    )

    # 鱼眼相机去畸变
    map1, map2 = cv2.fisheye.initUndistortRectifyMap(
        K, D, np.eye(3), newK, (w, h), cv2.CV_16SC2
    )
    undist = cv2.remap(img, map1, map2, interpolation=cv2.INTER_LINEAR)

    return undist, newK


def undistort_image_pinhole(img, K, D, balance=0.0):
    """针孔相机去畸变"""
    h, w = img.shape[:2]
    K = np.asarray(K, np.float32)
    D = np.asarray(D, np.float32).reshape(-1)

    # 计算新内参矩阵
    newK, roi = cv2.getOptimalNewCameraMatrix(
        K, D, (w, h), balance, (w, h), centerPrincipalPoint=False
    )

    # 针孔相机去畸变
    undist = cv2.undistort(img, K, D, None, newK)

    return undist, newK


def undistort_image(img, K, D, camera_type="pinhole_camera", balance=0.0):
    """通用去畸变函数，根据相机类型选择相应方法"""
    if camera_type == "fisheye_camera":
        return undistort_image_fisheye(img, K, D, balance)
    else:
        return undistort_image_pinhole(img, K, D, balance)


def project_points_fisheye(pts_cam, K, D=None):
    """鱼眼相机投影"""
    pts_cam = np.asarray(pts_cam, dtype=np.float32)
    if pts_cam.ndim != 2 or pts_cam.shape[1] != 3:
        return None
    # 深度截断：与 `cr_baidu_json.py` 保持一致，避免由于部分角点在相机后方(z<=0)
    # 导致投影直接失败；将其夹断到一个小正数继续投影。
    # 注意：这不会保证几何完全正确，但能保证“被截断目标”至少能画出3D框轮廓。
    pts_cam[:, 2] = np.maximum(pts_cam[:, 2], 0.1)

    K = np.asarray(K, np.float32)

    # 处理畸变参数
    if D is None or len(D) == 0:
        D_use = np.zeros(4, dtype=np.float32)
    else:
        D_use = np.asarray(D, np.float32).reshape(-1)
        # 鱼眼相机只需要前4个参数
        if len(D_use) < 4:
            D_use = np.append(D_use, np.zeros(4 - len(D_use), dtype=np.float32))
        elif len(D_use) > 4:
            D_use = D_use[:4]

    try:
        # 鱼眼相机投影
        pts_cam_reshaped = pts_cam.reshape(-1, 1, 3)
        imgpts, _ = cv2.fisheye.projectPoints(
            pts_cam_reshaped,
            np.zeros(3, dtype=np.float32),
            np.zeros(3, dtype=np.float32),
            K,
            D_use
        )
    except Exception as e:
        print(f"[WARN] 鱼眼投影失败: {e}")
        return None

    uv = imgpts.reshape(-1, 2)
    if not np.isfinite(uv).all():
        return None

    return uv.astype(int)


def project_points_pinhole(pts_cam, K, D=None):
    """针孔相机投影"""
    pts_cam = np.asarray(pts_cam, dtype=np.float32)
    if pts_cam.ndim != 2 or pts_cam.shape[1] != 3:
        return None
    # 深度截断：与 `cr_baidu_json.py` 保持一致，避免由于部分角点在相机后方(z<=0)
    # 导致投影直接失败；将其夹断到一个小正数继续投影。
    pts_cam[:, 2] = np.maximum(pts_cam[:, 2], 0.1)

    K = np.asarray(K, np.float32)

    # 处理畸变参数
    if D is None or len(D) == 0:
        D_use = None
    else:
        D_use = np.asarray(D, np.float32).reshape(-1)

    try:
        # 针孔相机投影
        imgpts, _ = cv2.projectPoints(
            pts_cam,
            np.zeros(3, dtype=np.float32),
            np.zeros(3, dtype=np.float32),
            K,
            D_use
        )
    except Exception as e:
        print(f"[WARN] 针孔投影失败: {e}")
        return None

    uv = imgpts.reshape(-1, 2)
    if not np.isfinite(uv).all():
        return None

    return uv.astype(int)


def project_points_cam(pts_cam, K, D=None, camera_type="pinhole_camera"):
    """通用投影函数，根据相机类型选择相应方法"""
    if camera_type == "fisheye_camera":
        return project_points_fisheye(pts_cam, K, D)
    else:
        return project_points_pinhole(pts_cam, K, D)


def draw_edges(img, pts2, color=(0, 255, 0), thickness=2):
    """绘制3D框的边"""
    pts2 = np.asarray(pts2, dtype=np.int32)
    if pts2.shape != (8, 2):
        return

    # 定义12条边
    edges = [
        (0, 1), (1, 2), (2, 3), (3, 0),  # 底面
        (4, 5), (5, 6), (6, 7), (7, 4),  # 顶面
        (0, 4), (1, 5), (2, 6), (3, 7)  # 侧面
    ]

    # 使用稍暗的颜色
    dark_color = tuple(int(c * 0.7) for c in color)

    for i, j in edges:
        cv2.line(img, tuple(pts2[i]), tuple(pts2[j]), dark_color, thickness)

    # 绘制角点
    for i in range(8):
        cv2.circle(img, (int(pts2[i, 0]), int(pts2[i, 1])), 3, color, -1)


def quat_xyzw_to_rotmat(quat):
    """
    quat: [qx, qy, qz, qw]（与 scipy Rotation.as_quat() 输出顺序一致）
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


def reconstruct_3d_box_from_annotation(ann):
    """从标注信息重建3D框"""
    # xyz/whl 必须；旋转优先使用 rot_cam_quat，其次使用 theta（兼容旧数据）
    if not all(k in ann for k in ("xyz", "whl")):
        return None

    try:
        x, y, z = map(float, ann["xyz"])
        w, h, l = map(float, ann["whl"])  # 注意：whl顺序是width, height, length

        # 构建局部坐标系下的8个角点
        # 注意：这里假设长度方向是x，宽度方向是z，高度方向是y
        corners_local = np.array([
            [-l / 2, -h / 2, -w / 2],  # 左后下
            [-l / 2, -h / 2, +w / 2],  # 右后下
            [-l / 2, +h / 2, +w / 2],  # 右后上
            [-l / 2, +h / 2, -w / 2],  # 左后上
            [+l / 2, -h / 2, -w / 2],  # 左前下
            [+l / 2, -h / 2, +w / 2],  # 右前下
            [+l / 2, +h / 2, +w / 2],  # 右前上
            [+l / 2, +h / 2, -w / 2],  # 左前上
        ], dtype=np.float32)

        # 优先使用 rot_cam_quat（xyzw）旋转
        if "rot_cam_quat" in ann and ann["rot_cam_quat"] is not None:
            rot = quat_xyzw_to_rotmat(ann["rot_cam_quat"])
            if rot is not None:
                # 旋转并平移到世界/相机坐标
                corners_world = corners_local @ rot.T + np.array(
                    [x, y, z], dtype=np.float32
                )
                return corners_world

        # 回退：使用 theta（绕 y 轴旋转）
        if "theta" not in ann or ann["theta"] is None:
            return None
        theta = float(ann["theta"])
        c, s = np.cos(theta), np.sin(theta)
        Ry = np.array(
            [
                [c, 0, s],
                [0, 1, 0],
                [-s, 0, c],
            ],
            dtype=np.float32,
        )

        # 旋转并平移到世界坐标
        corners_world = corners_local @ Ry.T + np.array(
            [x, y, z], dtype=np.float32
        )

        return corners_world
    except Exception as e:
        print(f"[WARN] 重建3D框失败: {e}")
        return None


# ------------ 虚拟视角支持（与 cr_cam13_img_json.py 输出对齐） ------------
def apply_virtual_view_rotation(corners_cam, cal, enabled: bool):
    """
    若 calibration 中包含 virtual_view.R，则对 3D 角点应用同一旋转，以匹配“虚拟相机视角”。

    约定：cr_cam13_img_json.py 中对 3D 点采用 row-vector 右乘 R：pts' = pts @ R
    因此这里对 corners_cam 使用相同操作。
    """
    if not enabled:
        return corners_cam
    if corners_cam is None:
        return None
    if not isinstance(cal, dict):
        return corners_cam
    vv = cal.get("virtual_view", None)
    if not isinstance(vv, dict):
        return corners_cam
    R = vv.get("R", None)
    if R is None:
        return corners_cam
    try:
        r = np.asarray(R, dtype=np.float32).reshape(3, 3)
        pts = np.asarray(corners_cam, dtype=np.float32).reshape(-1, 3)
        if pts.shape[0] != 8:
            return corners_cam
        pts2 = pts @ r
        if not np.isfinite(pts2).all():
            return corners_cam
        return pts2
    except Exception:
        return corners_cam


# ------------ 可视化类 ------------
class Visualizer:
    """可视化类，支持针孔和鱼眼相机"""

    # 类别颜色映射
    COLORS = {
        'car': (0, 0, 255),  # 红色
        'truck': (0, 255, 0),  # 绿色
        'bus': (255, 0, 0),  # 蓝色
        'pedestrian': (0, 255, 255),  # 黄色
        'bicycle': (255, 0, 255),  # 紫色
        'motorcycle': (255, 165, 0),  # 橙色
        'traffic_cone': (128, 0, 128),  # 紫色
        'unknown': (128, 128, 128)  # 灰色
    }

    def __init__(self, out_dir, undistort=False, balance=0.0, debug=False, use_virtual_view=False):
        """
        初始化可视化器

        Args:
            out_dir: 输出目录
            undistort: 是否进行去畸变
            balance: 去畸变平衡参数 (0.0-1.0)
            debug: 是否输出调试信息
        """
        self.out_dir = out_dir
        self.undistort = undistort
        self.balance = balance
        self.debug = debug
        self.use_virtual_view = bool(use_virtual_view)

        safe_mkdir(out_dir)

        # 统计信息
        self.stats = {
            'total_processed': 0,
            'success_count': 0,
            'failed_count': 0,
            'camera_types': Counter(),
            'projection_methods': Counter()
        }

        if debug:
            print(
                f"[INFO] 初始化可视化器: undistort={undistort}, balance={balance}, "
                f"use_virtual_view={self.use_virtual_view}"
            )

    def _extract_calibration(self, cal):
        """
        从校准信息中提取相机参数

        Returns:
            K: 内参矩阵
            D: 畸变系数
            camera_type: 相机类型
            width: 图像宽度
            height: 图像高度
        """
        if not isinstance(cal, dict):
            print(f"[WARN] 无效的校准信息: {cal}")
            return None, None, "pinhole_camera", None, None

        # 获取相机类型
        camera_type = get_camera_type_from_cal(cal)

        # 提取内参矩阵K
        K = None
        if 'K' in cal and cal['K'] is not None:
            K = np.array(cal['K'], dtype=np.float32)
        elif 'P' in cal and isinstance(cal['P'], list) and len(cal['P']) == 12:
            P = np.array(cal['P'], dtype=np.float32).reshape(3, 4)
            K = P[:, :3]

        # 提取畸变系数D
        D = cal.get('D', [])
        if D is None:
            D = []

        # 图像尺寸
        width = cal.get('width', None)
        height = cal.get('height', None)

        # 如果没有有效的K，使用默认值
        if K is None:
            if width and height:
                cx = width / 2
                cy = height / 2
                fx = fy = min(width, height) * 0.8
                K = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1]], dtype=np.float32)
            else:
                K = np.array([[700, 0, 600], [0, 700, 360], [0, 0, 1]], dtype=np.float32)

        return K, D, camera_type, width, height

    def analyze_dataset(self, images, annotations, calibrations):
        """分析数据集"""
        print("\n" + "=" * 60)
        print("数据集分析")
        print("=" * 60)

        n_images = len(images)
        n_annotations = len(annotations)
        n_calibrations = len(calibrations)

        print(f"图像数量: {n_images}")
        print(f"标注数量: {n_annotations}")
        print(f"校准信息数量: {n_calibrations}")

        if n_images != n_annotations or n_images != n_calibrations:
            print(f"[WARN] 数量不匹配: images={n_images}, annotations={n_annotations}, calibrations={n_calibrations}")
            n = min(n_images, n_annotations, n_calibrations)
            print(f"将以最小数量 {n} 进行处理")
        else:
            n = n_images

        # 统计相机类型
        cam_types = Counter()
        for cal in calibrations[:n]:
            _, _, camera_type, _, _ = self._extract_calibration(cal)
            cam_types[camera_type] += 1

        print(f"\n相机类型分布:")
        for cam_type, count in cam_types.items():
            print(f"  {cam_type}: {count} ({count / n * 100:.1f}%)")

        # 统计标注类别
        class_dist = Counter()
        total_objs = 0
        for anns in annotations[:n]:
            if anns:
                for ann in anns:
                    class_name = ann.get('category_name', 'unknown')
                    class_dist[class_name] += 1
                    total_objs += 1

        print(f"\n标注类别分布 (共 {total_objs} 个对象):")
        for class_name, count in class_dist.most_common():
            print(f"  {class_name}: {count} ({count / total_objs * 100:.1f}%)")

        # 统计每张图像的标注数量
        ann_counts = [len(anns) for anns in annotations[:n] if anns]
        if ann_counts:
            print(f"\n每图标注数量统计:")
            print(f"  平均: {np.mean(ann_counts):.1f}")
            print(f"  最小: {np.min(ann_counts)}")
            print(f"  最大: {np.max(ann_counts)}")
            print(f"  中位数: {np.median(ann_counts)}")

        return n

    def visualize_one(self, idx, img_path, anns, cal):
        """可视化单个样本"""
        # 检查图像是否存在
        if not os.path.exists(img_path):
            if self.debug:
                print(f"[DEBUG] 图像不存在: {img_path}")
            self.stats['failed_count'] += 1
            return False, None

        # 检查标注是否为空
        if not anns:
            if self.debug:
                print(f"[DEBUG] 样本 {idx} 没有标注")
            self.stats['failed_count'] += 1
            return False, None

        # 加载图像
        img = mmcv.imread(img_path)
        if img is None:
            if self.debug:
                print(f"[DEBUG] 无法加载图像: {img_path}")
            self.stats['failed_count'] += 1
            return False, None

        # 提取相机参数
        K, D, camera_type, cal_width, cal_height = self._extract_calibration(cal)
        if K is None:
            if self.debug:
                print(f"[DEBUG] 样本 {idx} 无效的相机参数")
            self.stats['failed_count'] += 1
            return False, None

        # 更新统计
        self.stats['camera_types'][camera_type] += 1
        self.stats['total_processed'] += 1

        # 获取图像尺寸
        H, W = img.shape[:2]

        # 检查校准尺寸与图像尺寸是否匹配
        if cal_width and cal_height and (cal_width != W or cal_height != H):
            if self.debug:
                print(f"[DEBUG] 尺寸不匹配: 校准({cal_width}x{cal_height}) vs 图像({W}x{H})")
                print(img_path)

        # 去畸变处理
        undist_ok = False
        if self.undistort:
            try:
                if self.debug:
                    print(f"[DEBUG] 对 {camera_type} 进行去畸变")

                img, K = undistort_image(img, K, D, camera_type, self.balance)
                H, W = img.shape[:2]
                undist_ok = True

                if self.debug:
                    print(f"[DEBUG] 去畸变成功，新尺寸: {W}x{H}")
            except Exception as e:
                print(f"[WARN] 样本 {idx} 去畸变失败 ({camera_type}): {e}")

        # 创建信息面板
        panel = np.zeros((80, W, 3), dtype=np.uint8)
        info_text = f"Sample {idx} | Objects: {len(anns)} | Camera: {camera_type}"
        if self.undistort:
            info_text += " | Undistorted" if undist_ok else " | Undistort failed"

        cv2.putText(panel, info_text, (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)

        # 绘制每个标注
        for ann_idx, ann in enumerate(anns):
            category = ann.get('category_name', 'unknown')
            color = self.COLORS.get(category, self.COLORS['unknown'])
            pts_cam_final = None  # 记录最终用于投影/可视化的相机系角点（用于在类别旁打印）
            text_x, text_y = None, None  # 文字绘制起点（取 bbox2d 的左上角附近）

            # 绘制2D边界框
            if "bbox2d" in ann:
                x1, y1, x2, y2 = clip_bbox(ann["bbox2d"], W, H)
                cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)

                # 在框上方显示类别和ID
                label = f"{category}"
                text_x, text_y = int(x1), int(max(y1 - 8, 20))
                cv2.putText(img, label, (text_x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2)

            # 尝试多种方法绘制3D框
            projection_method = "none"

            # # 方法A: 如果有corners_cam且已去畸变，使用corners_cam + 新K
            # if undist_ok and "corners_cam" in ann:
            #     pts2 = project_points_cam(
            #         ann["corners_cam"], K, D=None, camera_type=camera_type
            #     )
            #     if pts2 is not None and pts2.shape == (8, 2):
            #         draw_edges(img, pts2, color, thickness=2)
            #         projection_method = "corners_cam_undistorted"

            # # 方法B: 如果有corners2d，直接使用
            # if projection_method == "none" and "corners2d" in ann:
            #     try:
            #         pts2 = np.asarray(ann["corners2d"], dtype=np.float32)
            #         if pts2.shape == (8, 2) and np.isfinite(pts2).all():
            #             # 检查点是否在合理范围内
            #             if np.all((pts2[:, 0] >= -W * 4) & (pts2[:, 0] <= W * 4) &
            #                       (pts2[:, 1] >= -H * 4) & (pts2[:, 1] <= H * 4)):
            #                 draw_edges(img, pts2, (255, 0, 0), thickness=2)  # 红色表示直接使用corners2d
            #                 projection_method = "corners2d_direct"
            #     except Exception as e:
            #         if self.debug:
            #             print(f"[DEBUG] 使用corners2d失败: {e}")

            # 方法C: 重建3D框并投影
            if projection_method == "none":
                corners_cam = reconstruct_3d_box_from_annotation(ann)
                if corners_cam is not None:
                    # 若数据是“虚拟视角生成”的（例如 pitch 调整），这里需要同步旋转 3D 框
                    corners_cam = apply_virtual_view_rotation(
                        corners_cam, cal, enabled=self.use_virtual_view
                    )
                    pts_cam_final = corners_cam
                    # 根据是否去畸变选择D参数
                    D_for_proj = None if undist_ok else D
                    # D_for_proj = None
                    print(camera_type)
                    pts2 = project_points_cam(
                        corners_cam, K, D_for_proj, camera_type
                    )

                    if pts2 is not None and pts2.shape == (8, 2):
                        # 检查点是否在合理范围内
                        if np.all((pts2[:, 0] >= -W * 4) & (pts2[:, 0] <= W * 4) &
                                  (pts2[:, 1] >= -H * 4) & (pts2[:, 1] <= H * 4)):
                            draw_edges(img, pts2, (0, 255, 0), thickness=2)  # 绿色表示重建投影
                            projection_method = "reconstructed"

            # 更新投影方法统计
            if projection_method != "none":
                self.stats['projection_methods'][projection_method] += 1
            else:
                if self.debug:
                    print(f"[DEBUG] 样本 {idx} 对象 {ann_idx} 所有投影方法都失败")

            # 在类别旁边打印最终 pts_cam（用紧凑字符串展示，避免文本过长）
            if pts_cam_final is not None and text_x is not None and text_y is not None:
                try:
                    pc = np.asarray(pts_cam_final, dtype=np.float32).reshape(-1, 3)
                    # 竖排打印：避免横向过长难以阅读
                    base_x = int(text_x)
                    base_y = int(min(H - 5, text_y + 22))
                    font_scale = 0.55
                    thickness = 1
                    line_h = 16
                    for pi in range(min(8, pc.shape[0])):
                        y = base_y + pi * line_h
                        if y > H - 2:
                            break
                        # 每行只显示一个角点，格式尽量短
                        line = f"{pi}:{pc[pi,0]:.2f},{pc[pi,1]:.2f},{pc[pi,2]:.2f}"
                        cv2.putText(
                            img,
                            line,
                            (base_x, y),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            font_scale,
                            color,
                            thickness,
                        )
                except Exception:
                    pass

        # 合并面板和图像
        out_img = np.vstack([panel, img])

        # 保存结果
        out_path = os.path.join(self.out_dir, f"sample_{idx:06d}.jpg")
        mmcv.imwrite(out_img, out_path)

        self.stats['success_count'] += 1
        return True, out_path

    def create_gallery(self, image_paths):
        """创建HTML图库"""
        html_content = [
            "<!DOCTYPE html>",
            "<html>",
            "<head>",
            "<meta charset='utf-8'>",
            "<title>3D/2D 可视化结果</title>",
            "<style>",
            "body { font-family: Arial, sans-serif; margin: 20px; background: #f5f5f5; }",
            "h1 { color: #333; }",
            ".stats { background: white; padding: 15px; border-radius: 5px; margin-bottom: 20px; box-shadow: 0 2px 5px rgba(0,0,0,0.1); }",
            ".grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(400px, 1fr)); gap: 20px; }",
            ".card { background: white; border-radius: 5px; overflow: hidden; box-shadow: 0 2px 5px rgba(0,0,0,0.1); transition: transform 0.2s; }",
            ".card:hover { transform: translateY(-5px); }",
            ".card img { width: 100%; height: auto; display: block; }",
            ".card .info { padding: 10px; font-size: 12px; color: #666; }",
            "</style>",
            "</head>",
            "<body>",
            f"<h1>3D/2D 可视化结果 ({len(image_paths)} 张)</h1>",
        ]

        # 添加统计信息
        html_content.append("<div class='stats'>")
        html_content.append(f"<p><strong>处理统计:</strong></p>")
        html_content.append(f"<p>成功处理: {self.stats['success_count']}</p>")
        html_content.append(f"<p>失败处理: {self.stats['failed_count']}</p>")
        html_content.append(f"<p>总计: {self.stats['total_processed']}</p>")

        if self.stats['camera_types']:
            html_content.append("<p><strong>相机类型分布:</strong></p>")
            for cam_type, count in self.stats['camera_types'].items():
                html_content.append(f"<p>{cam_type}: {count}</p>")

        if self.stats['projection_methods']:
            html_content.append("<p><strong>投影方法分布:</strong></p>")
            for method, count in self.stats['projection_methods'].items():
                html_content.append(f"<p>{method}: {count}</p>")

        html_content.append("</div>")

        # 添加说明
        html_content.append("<div class='stats'>")
        html_content.append("<p><strong>图例说明:</strong></p>")
        html_content.append("<p>• <span style='color:red'>红色</span>: 直接使用corners2d</p>")
        html_content.append("<p>• <span style='color:green'>绿色</span>: 重建3D框并投影</p>")
        html_content.append("<p>• <span style='color:blue'>蓝色</span>: 类别边界框</p>")
        if self.undistort:
            html_content.append("<p>• 图像已去畸变处理</p>")
        html_content.append("</div>")

        # 添加图片网格
        html_content.append("<div class='grid'>")

        for img_path in image_paths:
            img_name = os.path.basename(img_path)
            html_content.append(f"""
            <div class='card'>
                <img src='{img_name}' alt='{img_name}'>
                <div class='info'>{img_name}</div>
            </div>
            """)

        html_content.append("</div>")
        html_content.append("</body>")
        html_content.append("</html>")

        # 写入HTML文件
        out_html = os.path.join(self.out_dir, "visualization_gallery.html")
        with open(out_html, "w", encoding="utf-8") as f:
            f.write("\n".join(html_content))

        print(f"[INFO] 已创建图库: {out_html}")
        return out_html

    def print_stats(self):
        """打印统计信息"""
        print("\n" + "=" * 60)
        print("处理统计")
        print("=" * 60)
        print(f"总处理样本: {self.stats['total_processed']}")
        print(f"成功: {self.stats['success_count']}")
        print(f"失败: {self.stats['failed_count']}")

        if self.stats['success_count'] > 0:
            success_rate = self.stats['success_count'] / self.stats['total_processed'] * 100
            print(f"成功率: {success_rate:.1f}%")

        if self.stats['camera_types']:
            print("\n相机类型:")
            for cam_type, count in self.stats['camera_types'].items():
                print(f"  {cam_type}: {count}")

        if self.stats['projection_methods']:
            print("\n投影方法:")
            for method, count in self.stats['projection_methods'].items():
                print(f"  {method}: {count}")


# ------------ 命令行接口 ------------
def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description="3D/2D 可视化（支持针孔和鱼眼相机）")

    parser.add_argument(
        "--data_path",
        required=True,
        help="数据集JSON文件路径（包含images/annotations/calibrations）"
    )

    parser.add_argument(
        "--output_dir",
        default="./vis_outputess18",
        help="输出目录路径"
    )

    parser.add_argument(
        "--max_samples",
        type=int,
        default=500,
        help="最大处理样本数"
    )

    parser.add_argument(
        "--undistort",
        action="store_true",
        help="启用图像去畸变"
    )

    parser.add_argument(
        "--balance",
        type=float,
        default=0.0,
        help="去畸变平衡参数 (0.0-1.0)"
    )

    parser.add_argument(
        "--start_idx",
        type=int,
        default=0,
        help="起始样本索引"
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="启用调试模式，输出详细信息"
    )
    parser.add_argument(
        "--use_virtual_view",
        action="store_true",
        help="启用 virtual_view.R：对 3D 框应用虚拟视角旋转（用于 cr_cam13_img_json.py 生成的 json）",
    )

    return parser.parse_args()


# ------------ 主函数 ------------
def main():
    """主函数"""
    args = parse_args()

    # 检查输入文件
    if not os.path.exists(args.data_path):
        print(f"[ERROR] 数据文件不存在: {args.data_path}")
        return

    # 创建输出目录
    safe_mkdir(args.output_dir)

    # 加载数据集
    print(f"[INFO] 加载数据集: {args.data_path}")
    data, images, annotations, calibrations = load_dataset(args.data_path)

    if not images:
        print("[ERROR] 数据集中没有图像")
        return

    if not annotations:
        print("[ERROR] 数据集中没有标注")
        return

    if not calibrations:
        print("[ERROR] 数据集中没有校准信息")
        return

    # 创建可视化器
    viz = Visualizer(
        args.output_dir,
        undistort=args.undistort,
        balance=args.balance,
        debug=args.debug,
        use_virtual_view=args.use_virtual_view,
    )

    # 分析数据集
    n = viz.analyze_dataset(images, annotations, calibrations)

    # 限制处理数量
    end_idx = min(args.start_idx + args.max_samples, n)
    print(f"\n[INFO] 处理样本范围: {args.start_idx} 到 {end_idx - 1}")

    # 处理每个样本
    saved_paths = []

    # 只保留 cam8
    # 注意：Python 中 ("cam8") 不是元组，是字符串；需要 ("cam8",) 或 ["cam8"] 才能正确按“整段cam名”筛选
    keep_cams = ("cam10","cam8","cam9","cam11","cam0","cam1","cam3")
    # keep_cams = ("front_right","back_right","front_left","back_left","back","front","front_long")
    for idx in range(args.start_idx, end_idx):
        img_path = images[idx]

        p = str(img_path).lower()
        if not any(k in p for k in keep_cams):
            continue

        anns = annotations[idx]
        cal = calibrations[idx]

        if idx % 10 == 0:
            print(f"[INFO] 处理进度: {idx}/{end_idx - 1}")

        success, out_path = viz.visualize_one(idx, img_path, anns, cal)

        if success:
            saved_paths.append(out_path)

    # 打印统计信息
    viz.print_stats()

    # 创建图库
    if saved_paths:
        viz.create_gallery(saved_paths)
        print(f"\n[SUCCESS] 可视化完成! 结果保存在: {args.output_dir}")
        print(f"请用浏览器打开: {os.path.join(args.output_dir, 'visualization_gallery.html')}")
    else:
        print("\n[WARNING] 没有成功处理的样本")


if __name__ == "__main__":
    main()