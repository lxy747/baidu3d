# #!/usr/bin/env python3
# # -*- coding: utf-8 -*-
# """
# 用 XML 预标注 + 映射表更新 3D JSON：
# - 继续支持：按 IoU 匹配、类别别名、严格类别映射（car/truck/no_motor_bike/person 约束）
# - 新增：利用 XML 做“遮挡/可见性”过滤：
#     * --require_xml_match_to_keep  ：未匹配到 XML 就丢弃（典型地去掉“只在雷达出现”的遮挡实例）
#     * --drop_if_xml_occluded       ：若 XML 目标标注了 occluded/truncated/difficult 等为真则丢弃
#     * --min_visible_frac           ：交并比以外的“交/面积”过滤（可选：以3d/xml/union为分母）
#
# 统计项新增：dropped_xml_occluded、dropped_low_visible_frac
# """
#
# import os, json, argparse, collections, xml.etree.ElementTree as ET
# from typing import Dict, List, Any, Tuple
#
# # --------------------- 基础工具 ---------------------
# def norm_path(p: str, lower: bool) -> str:
#     q = os.path.normpath(p)
#     return q.lower() if lower else q
#
# def iou_xyxy(a, b) -> float:
#     ax1, ay1, ax2, ay2 = a
#     bx1, by1, bx2, by2 = b
#     ix1, iy1 = max(ax1, bx1), max(ay1, by1)
#     ix2, iy2 = min(ax2, bx2), min(ay2, by2)
#     iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
#     inter = iw * ih
#     aw = max(0.0, ax2 - ax1); ah = max(0.0, ay2 - ay1)
#     bw = max(0.0, bx2 - bx1); bh = max(0.0, by2 - by1)
#     union = aw * ah + bw * bh - inter
#     return float(inter / union) if union > 0 else 0.0
#
# def box_area(b):
#     return max(0.0, b[2]-b[0]) * max(0.0, b[3]-b[1])
#
# def inter_area(a, b):
#     ax1, ay1, ax2, ay2 = a
#     bx1, by1, bx2, by2 = b
#     ix1, iy1 = max(ax1, bx1), max(ay1, by1)
#     ix2, iy2 = min(ax2, bx2), min(ay2, by2)
#     return max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
#
# def _norm_cat(cat: str, alias: Dict[str,str]) -> str:
#     if not cat: return cat
#     lk = str(cat).strip().lower()
#     return alias.get(lk, cat)
#
# def load_alias(path: str) -> Dict[str,str]:
#     if not path: return {}
#     mp = json.load(open(path, "r", encoding="utf-8"))
#     return {str(k).lower(): str(v) for k, v in mp.items()}
#
# def load_mapping(map_json: str, lower: bool) -> Dict[str,dict]:
#     dstname2rec: Dict[str,dict] = {}
#     with open(map_json, "r", encoding="utf-8") as f:
#         first = f.read(2); f.seek(0)
#         if first.strip().startswith('['):
#             arr = json.load(f)
#             for rec in arr:
#                 dn = str(rec.get("dst_name","")).strip()
#                 if dn: dstname2rec[dn] = rec
#         else:
#             for line in f:
#                 line = line.strip()
#                 if not line: continue
#                 rec = json.loads(line)
#                 dn = str(rec.get("dst_name","")).strip()
#                 if dn: dstname2rec[dn] = rec
#     for rec in dstname2rec.values():
#         for k in ("src_path","dst_path"):
#             v = rec.get(k, None)
#             rec[k+"_norm"] = norm_path(v, lower) if isinstance(v, str) else None
#     return dstname2rec
#
# # --------------------- 解析 XML（含遮挡标志） ---------------------
# def _truthy_txt(x: str) -> bool:
#     if x is None: return False
#     t = str(x).strip().lower()
#     return t in {"1","true","yes","y","t"}
#
# def parse_voc_xml(xml_path: str, alias: Dict[str,str]) -> List[Dict[str,Any]]:
#     """
#     返回 det 列表，每个 det:
#       {
#         category, bbox[x1,y1,x2,y2], score,
#         flags: {occluded:bool, truncated:bool, difficult:bool, visibility:float or None}
#       }
#     兼容不存在这些字段的 XML（默认 False/None）
#     """
#     try:
#         tree = ET.parse(xml_path)
#         root = tree.getroot()
#     except Exception:
#         return []
#     dets = []
#     for obj in root.findall("object"):
#         name = obj.findtext("name")
#         bb = obj.find("bndbox")
#         if name is None or bb is None: continue
#         try:
#             xmin = float(bb.findtext("xmin")); ymin = float(bb.findtext("ymin"))
#             xmax = float(bb.findtext("xmax")); ymax = float(bb.findtext("ymax"))
#         except Exception:
#             continue
#         if xmax <= xmin or ymax <= ymin: continue
#
#         score_txt = bb.findtext("score")
#         if score_txt is None: score_txt = obj.findtext("score")
#         try: score = float(score_txt) if score_txt is not None else 1.0
#         except Exception: score = 1.0
#
#         # 读取常见遮挡/截断标志（VOC/自定义）
#         occluded   = _truthy_txt(obj.findtext("occluded")) or _truthy_txt(bb.findtext("occluded"))
#         truncated  = _truthy_txt(obj.findtext("truncated")) or _truthy_txt(bb.findtext("truncated"))
#         difficult  = _truthy_txt(obj.findtext("difficult")) or _truthy_txt(bb.findtext("difficult"))
#         visibility = obj.findtext("visibility")
#         try: visibility = float(visibility) if visibility is not None else None
#         except Exception: visibility = None
#         # 兼容自定义标签名
#         occluded = occluded or _truthy_txt(obj.findtext("occl")) or _truthy_txt(bb.findtext("occl"))
#
#         dets.append({
#             "category": alias.get(str(name).strip().lower(), name),
#             "bbox": [xmin, ymin, xmax, ymax],
#             "score": score,
#             "flags": {
#                 "occluded": bool(occluded),
#                 "truncated": bool(truncated),
#                 "difficult": bool(difficult),
#                 "visibility": visibility
#             }
#         })
#     return dets
#
# # --------------------- 严格类别映射 ---------------------
# _ALLOWED_REMAPS_DEFAULT: Dict[str, set] = {
#     "car": {"car", "van","truck"},
#     "truck": {"bus", "truck", "van", "car"},  # 允许 truck -> van / car
#     "no_motor_bike": {"motorcyclist", "bicyclist", "tricyclist", "motorcycle", "bicycle"},
#     "person": {"person"},
# }
# def is_allowed_remap(old_cat: str, new_cat: str, allowed_map: Dict[str, set]) -> bool:
#     if not old_cat or not new_cat: return False
#     o = str(old_cat).strip().lower(); n = str(new_cat).strip().lower()
#     if o in allowed_map: return n in allowed_map[o]
#     return False  # 未列入规则的旧类：保守不改
#
# # --------------------- 主流程 ---------------------
# def update_3d_by_xml_map(
#     in_json: str, xml_dir: str, map_json: str, out_json: str,
#     map_key_field: str = "src_path", iou_min: float = 0.30,
#     drop_unmatched: bool = False, drop_no_bbox2d: bool = False,
#     case_insensitive_paths: bool = False, cat_alias_json: str = "",
#     use_strict_remap: bool = True,
#     # === 新增：遮挡/可见性过滤开关 ===
#     require_xml_match_to_keep: bool = False,
#     drop_if_xml_occluded: bool = False,
#     min_visible_frac: float = 0.0,
#     visible_frac_on: str = "3d",  # 3d|xml|union
#     visibility_threshold: float = -1.0  # 若 XML 有 visibility 数值且 < 阈值，则视为遮挡
# ):
#     lower = bool(case_insensitive_paths)
#     alias = load_alias(cat_alias_json)
#
#     dstname2rec = load_mapping(map_json, lower=lower)
#     data = json.load(open(in_json, "r", encoding="utf-8"))
#     images: List[str] = data["images"]
#     annos:  List[List[Dict[str,Any]]] = data["annotations"]
#
#     stat = collections.Counter()
#     rename_counter = collections.Counter()
#     blocked_counter = collections.Counter()
#
#     new_annos: List[List[Dict[str,Any]]] = []
#     allowed_map = _ALLOWED_REMAPS_DEFAULT
#
#     # 构建 key->dst_name 索引（一次）
#     key2dst = {}
#     kfield_norm = map_key_field + "_norm"
#     for dn, rec in dstname2rec.items():
#         k = rec.get(kfield_norm, None)
#         if k: key2dst.setdefault(k, dn)
#
#     for img_path, anns in zip(images, annos):
#         stat["images"] += 1
#         key_img = norm_path(img_path, lower)
#
#         dst_name = key2dst.get(key_img, None)
#         if not dst_name:
#             # 没映射：要不要直接丢图里的实例，交给 require_xml_match_to_keep & drop_unmatched 控制
#             if require_xml_match_to_keep:
#                 # 严格：这张图所有实例都按未匹配处理
#                 kept = []
#                 for a in anns:
#                     stat["instances"] += 1
#                     if drop_unmatched or require_xml_match_to_keep:
#                         stat["dropped_unmatched"] += 1
#                     else:
#                         kept.append(a)
#                 new_annos.append(kept)
#                 stat["no_map_hit"] += 1
#                 continue
#             else:
#                 new_annos.append(anns)
#                 stat["no_map_hit"] += 1
#                 # 仍然统计实例数
#                 stat["instances"] += len(anns)
#                 continue
#
#         xml_name = os.path.splitext(dst_name)[0] + ".xml"
#         xml_path = os.path.join(xml_dir, xml_name)
#         if not os.path.isfile(xml_path):
#             if require_xml_match_to_keep:
#                 kept = []
#                 for a in anns:
#                     stat["instances"] += 1
#                     if drop_unmatched or require_xml_match_to_keep:
#                         stat["dropped_unmatched"] += 1
#                     else:
#                         kept.append(a)
#                 new_annos.append(kept)
#                 stat["xml_missing"] += 1
#                 continue
#             else:
#                 new_annos.append(anns)
#                 stat["xml_missing"] += 1
#                 stat["instances"] += len(anns)
#                 continue
#
#         dets = parse_voc_xml(xml_path, alias=alias)
#         if not dets:
#             stat["xml_empty"] += 1
#             if require_xml_match_to_keep:
#                 kept = []
#                 for a in anns:
#                     stat["instances"] += 1
#                     if drop_unmatched or require_xml_match_to_keep:
#                         stat["dropped_unmatched"] += 1
#                     else:
#                         kept.append(a)
#                 new_annos.append(kept)
#                 continue
#
#         # 逐实例匹配/过滤
#         new_anns_for_img: List[Dict[str,Any]] = []
#         for a in anns:
#             stat["instances"] += 1
#             b = a.get("bbox2d", None)
#             if (not b) or len(b) != 4 or b[2] <= b[0] or b[3] <= b[1]:
#                 if drop_no_bbox2d:
#                     stat["dropped_no_bbox2d"] += 1
#                     continue
#                 else:
#                     new_anns_for_img.append(a)
#                     continue
#
#             # 找 IoU 最大 XML 目标
#             best_j, best_iou = -1, 0.0
#             for j, d in enumerate(dets):
#                 i = iou_xyxy(b, d["bbox"])
#                 if i > best_iou:
#                     best_iou, best_j = i, j
#
#             if best_j < 0 or best_iou < iou_min:
#                 # 未匹配
#                 if drop_unmatched or require_xml_match_to_keep:
#                     stat["dropped_unmatched"] += 1
#                     continue
#                 else:
#                     new_anns_for_img.append(a)
#                     continue
#
#             # 有匹配：可见性/遮挡过滤
#             det = dets[best_j]
#             # 1) XML 标志判定（可选）
#             if drop_if_xml_occluded:
#                 flags = det.get("flags", {})
#                 xml_occ = bool(flags.get("occluded", False) or flags.get("truncated", False) or flags.get("difficult", False))
#                 if xml_occ:
#                     stat["dropped_xml_occluded"] += 1
#                     continue
#                 vis = flags.get("visibility", None)
#                 if vis is not None and visibility_threshold >= 0.0 and vis < visibility_threshold:
#                     stat["dropped_xml_occluded"] += 1
#                     continue
#
#             # 2) “交/面积”可见比例（可选）
#             if min_visible_frac > 0.0:
#                 inter = inter_area(b, det["bbox"])
#                 denom = box_area(b) if visible_frac_on == "3d" else \
#                         box_area(det["bbox"]) if visible_frac_on == "xml" else \
#                         (box_area(b) + box_area(det["bbox"]) - inter)  # union
#                 frac = (inter / denom) if denom > 0 else 0.0
#                 if frac < min_visible_frac:
#                     stat["dropped_low_visible_frac"] += 1
#                     continue
#
#             # 类别改名（受严格映射约束）
#             old_cat = a.get("category_name", "")
#             new_cat = _norm_cat(det.get("category",""), alias)
#             if use_strict_remap and new_cat and old_cat and new_cat != old_cat:
#                 if is_allowed_remap(old_cat, new_cat, allowed_map):
#                     a["category_name"] = new_cat
#                     rename_counter[(old_cat, new_cat)] += 1
#                     stat["renamed"] += 1
#                 else:
#                     blocked_counter[(old_cat, new_cat)] += 1
#             elif (not use_strict_remap) and new_cat and new_cat != old_cat:
#                 a["category_name"] = new_cat
#                 rename_counter[(old_cat, new_cat)] += 1
#                 stat["renamed"] += 1
#
#             stat["matched"] += 1
#             new_anns_for_img.append(a)
#
#         new_annos.append(new_anns_for_img)
#
#     data["annotations"] = new_annos
#     with open(out_json, "w", encoding="utf-8") as f:
#         json.dump(data, f, ensure_ascii=False)
#
#     # 报告
#     print("\n[UPDATE SUMMARY]")
#     print(f"  images processed         : {stat['images']}")
#     print(f"  instances seen           : {stat['instances']}")
#     print(f"  map no-hit images        : {stat['no_map_hit']}")
#     print(f"  xml missing images       : {stat['xml_missing']}")
#     print(f"  xml empty images         : {stat['xml_empty']}")
#     print(f"  matched instances        : {stat['matched']}")
#     print(f"  renamed instances        : {stat['renamed']}")
#     print(f"  dropped unmatched        : {stat['dropped_unmatched']}")
#     print(f"  dropped no bbox2d        : {stat['dropped_no_bbox2d']}")
#     print(f"  dropped xml occluded     : {stat['dropped_xml_occluded']}")
#     print(f"  dropped low visible frac : {stat['dropped_low_visible_frac']}")
#     if rename_counter:
#         print("  top renames:")
#         for (o,n), c in rename_counter.most_common(20):
#             print(f"    {o} -> {n}: {c}")
#     if blocked_counter:
#         print("  blocked renames (by strict rules):")
#         for (o,n), c in blocked_counter.most_common(20):
#             print(f"    {o} -/-> {n}: {c}")
#
# def main():
#     ap = argparse.ArgumentParser("Update 3D JSON using XML with strict remap + occlusion filtering.")
#     ap.add_argument("--in_json", required=True)
#     ap.add_argument("--xml_dir", required=True)
#     ap.add_argument("--map_json", required=True)
#     ap.add_argument("--out_json", required=True)
#     ap.add_argument("--map_key_field", choices=["src_path","dst_path"], default="src_path")
#     ap.add_argument("--iou_min", type=float, default=0.50)   # car 0.7 person 0.45-0.7
#     ap.add_argument("--drop_unmatched", action="store_true")
#     ap.add_argument("--drop_no_bbox2d", action="store_true")
#     ap.add_argument("--case_insensitive_paths", action="store_true")
#     ap.add_argument("--cat_alias_json", default="")
#     ap.add_argument("--no_strict_remap", action="store_true",
#                     help="关闭严格类别映射（默认开启严格映射）")
#
#     # 遮挡/可见性过滤
#     ap.add_argument("--require_xml_match_to_keep", action="store_true",
#                     help="未匹配到 XML 则丢弃（强力去遮挡）")
#     ap.add_argument("--drop_if_xml_occluded", action="store_true",
#                     help="若 XML 标注了 occluded/truncated/difficult 则丢弃")
#     ap.add_argument("--min_visible_frac", type=float, default=0.0,
#                     help="最小可见重叠比例（交/分母），例如 0.2")
#     ap.add_argument("--visible_frac_on", choices=["3d","xml","union"], default="3d",
#                     help="分母选择：3d 框面积 / xml 框面积 / union")
#     ap.add_argument("--visibility_threshold", type=float, default=-1.0,
#                     help="若 XML 含 visibility 数值且 < 阈值 则视为遮挡（如 0.3）")
#
#     args = ap.parse_args()
#     update_3d_by_xml_map(
#         in_json=args.in_json,
#         xml_dir=args.xml_dir,
#         map_json=args.map_json,
#         out_json=args.out_json,
#         map_key_field=args.map_key_field,
#         iou_min=args.iou_min,
#         drop_unmatched=args.drop_unmatched,
#         drop_no_bbox2d=args.drop_no_bbox2d,
#         case_insensitive_paths=args.case_insensitive_paths,
#         cat_alias_json=args.cat_alias_json,
#         use_strict_remap=not args.no_strict_remap,
#         require_xml_match_to_keep=args.require_xml_match_to_keep,
#         drop_if_xml_occluded=args.drop_if_xml_occluded,
#         min_visible_frac=args.min_visible_frac,
#         visible_frac_on=args.visible_frac_on,
#         visibility_threshold=args.visibility_threshold
#     )
#
# if __name__ == "__main__":
#     main()

# #!/usr/bin/env python3
# # -*- coding: utf-8 -*-
#
# """
# 用 XML 预标注 + 映射表更新 3D JSON（增强版）：
# - 匹配 XML 时按类别/允许映射先筛候选，降低错配误过滤
# - 支持 bbox2d 为 xywh/xyxy/auto
# - 支持遮挡标志过滤（occluded/truncated/difficult/visibility），可配置 occ_fields
# - 新增：强力删除时（drop_unmatched 或 require_xml_match_to_keep），
#         距离本车 <= keep_near_m 的目标强制保留（默认 15m）
# """
#
# import os, json, argparse, collections, math
# import xml.etree.ElementTree as ET
# from typing import Dict, List, Any, Tuple, Optional
#
#
# # --------------------- 基础工具 ---------------------
# def norm_path(p: str, lower: bool) -> str:
#     q = os.path.normpath(p)
#     return q.lower() if lower else q
#
# def box_area(b):
#     return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
#
# def inter_area(a, b):
#     ax1, ay1, ax2, ay2 = a
#     bx1, by1, bx2, by2 = b
#     ix1, iy1 = max(ax1, bx1), max(ay1, by1)
#     ix2, iy2 = min(ax2, bx2), min(ay2, by2)
#     return max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
#
# def iou_xyxy(a, b) -> float:
#     inter = inter_area(a, b)
#     union = box_area(a) + box_area(b) - inter
#     return float(inter / union) if union > 0 else 0.0
#
# def _norm_cat(cat: str, alias: Dict[str, str]) -> str:
#     if not cat:
#         return cat
#     lk = str(cat).strip().lower()
#     return alias.get(lk, cat)
#
# def load_alias(path: str) -> Dict[str, str]:
#     if not path:
#         return {}
#     mp = json.load(open(path, "r", encoding="utf-8"))
#     return {str(k).strip().lower(): str(v).strip() for k, v in mp.items()}
#
# def load_mapping(map_json: str, lower: bool) -> Dict[str, dict]:
#     dstname2rec: Dict[str, dict] = {}
#     with open(map_json, "r", encoding="utf-8") as f:
#         first = f.read(2)
#         f.seek(0)
#         if first.strip().startswith("["):
#             arr = json.load(f)
#             for rec in arr:
#                 dn = str(rec.get("dst_name", "")).strip()
#                 if dn:
#                     dstname2rec[dn] = rec
#         else:
#             for line in f:
#                 line = line.strip()
#                 if not line:
#                     continue
#                 rec = json.loads(line)
#                 dn = str(rec.get("dst_name", "")).strip()
#                 if dn:
#                     dstname2rec[dn] = rec
#
#     for rec in dstname2rec.values():
#         for k in ("src_path", "dst_path"):
#             v = rec.get(k, None)
#             rec[k + "_norm"] = norm_path(v, lower) if isinstance(v, str) else None
#     return dstname2rec
#
#
# # --------------------- bbox2d 格式修复 ---------------------
# def to_xyxy(b: List[float], fmt: str) -> Optional[List[float]]:
#     """
#     fmt:
#       - xyxy: [x1,y1,x2,y2]
#       - xywh: [x,y,w,h]
#       - auto: 若看起来像 xywh 则转，否则当 xyxy
#     """
#     if b is None or len(b) != 4:
#         return None
#     x1, y1, x2, y2 = map(float, b)
#
#     def valid_xyxy(bb):
#         return bb[2] > bb[0] and bb[3] > bb[1]
#
#     if fmt == "xyxy":
#         bb = [x1, y1, x2, y2]
#         return bb if valid_xyxy(bb) else None
#
#     if fmt == "xywh":
#         bb = [x1, y1, x1 + x2, y1 + y2]
#         return bb if valid_xyxy(bb) else None
#
#     # auto
#     guess_xywh = (x2 <= x1) or (y2 <= y1)
#     if guess_xywh:
#         bb = [x1, y1, x1 + x2, y1 + y2]
#         if valid_xyxy(bb):
#             return bb
#     bb = [x1, y1, x2, y2]
#     return bb if valid_xyxy(bb) else None
#
#
# # --------------------- 距离提取：用于近距保护 ---------------------
# def _as_float(x):
#     try:
#         return float(x)
#     except Exception:
#         return None
#
# def get_obj_distance_m(a: Dict[str, Any], mode: str = "auto") -> Optional[float]:
#     """
#     尽量从 annotation 里提取“距本车”的距离（单位：m）
#
#     mode:
#       - auto  : distance/depth 等字段 -> ego xy 平面距离 -> cam z
#       - ego_xy: sqrt(x^2+y^2) from ego center
#       - ego_xyz: sqrt(x^2+y^2+z^2) from ego center
#       - cam_z : cam center z
#       - cam_xyz: sqrt(x^2+y^2+z^2) from cam center
#     """
#     # 1) 直接已有的距离字段（优先）
#     for k in ("distance", "dist", "range", "depth", "radar_range"):
#         fv = _as_float(a.get(k, None))
#         if fv is not None:
#             return fv
#
#     def _get_vec(keys):
#         for k in keys:
#             v = a.get(k, None)
#             if isinstance(v, (list, tuple)) and len(v) >= 2:
#                 arr = [_as_float(v[i]) for i in range(min(3, len(v)))]
#                 if arr[0] is not None and arr[1] is not None:
#                     if len(arr) < 3:
#                         arr.append(0.0)
#                     elif arr[2] is None:
#                         arr[2] = 0.0
#                     return [arr[0], arr[1], arr[2]]
#             if isinstance(v, dict):
#                 x = _as_float(v.get("x", None))
#                 y = _as_float(v.get("y", None))
#                 z = _as_float(v.get("z", 0.0))
#                 if x is not None and y is not None:
#                     return [x, y, (0.0 if z is None else z)]
#         return None
#
#     ego = _get_vec(("center_ego", "ego_center", "location_ego", "pos_ego",
#                     "center_lidar", "lidar_center", "translation_ego"))
#     cam = _get_vec(("center_cam", "cam_center", "center3d_cam", "location_cam",
#                     "translation_cam"))
#
#     if mode == "auto":
#         if ego is not None:
#             return math.hypot(ego[0], ego[1])
#         if cam is not None:
#             if cam[2] is not None:
#                 return float(cam[2])
#             return math.sqrt(cam[0]*cam[0] + cam[1]*cam[1] + cam[2]*cam[2])
#         return None
#
#     if mode == "ego_xy" and ego is not None:
#         return math.hypot(ego[0], ego[1])
#     if mode == "ego_xyz" and ego is not None:
#         return math.sqrt(ego[0]*ego[0] + ego[1]*ego[1] + ego[2]*ego[2])
#     if mode == "cam_z" and cam is not None:
#         return float(cam[2])
#     if mode == "cam_xyz" and cam is not None:
#         return math.sqrt(cam[0]*cam[0] + cam[1]*cam[1] + cam[2]*cam[2])
#
#     return None
#
# def should_keep_near(a: Dict[str, Any], keep_near_m: float, near_dist_mode: str) -> bool:
#     if keep_near_m <= 0:
#         return False
#     d = get_obj_distance_m(a, mode=near_dist_mode)
#     return (d is not None) and (d <= keep_near_m)
#
#
# # --------------------- 解析 XML（含遮挡标志） ---------------------
# def _truthy_txt(x: str) -> bool:
#     if x is None:
#         return False
#     t = str(x).strip().lower()
#     if t in {"1", "true", "yes", "y", "t"}:
#         return True
#     try:
#         v = float(t)
#         return v != 0.0
#     except Exception:
#         return False
#
# def parse_voc_xml(xml_path: str, alias: Dict[str, str]) -> List[Dict[str, Any]]:
#     """
#     返回 det 列表，每个 det:
#       {
#         category, bbox[x1,y1,x2,y2], score,
#         flags: {occluded:bool, truncated:bool, difficult:bool, visibility:float or None}
#       }
#     """
#     try:
#         tree = ET.parse(xml_path)
#         root = tree.getroot()
#     except Exception:
#         return []
#
#     dets = []
#     for obj in root.findall("object"):
#         name = obj.findtext("name")
#         bb = obj.find("bndbox")
#         if name is None or bb is None:
#             continue
#         try:
#             xmin = float(bb.findtext("xmin")); ymin = float(bb.findtext("ymin"))
#             xmax = float(bb.findtext("xmax")); ymax = float(bb.findtext("ymax"))
#         except Exception:
#             continue
#         if xmax <= xmin or ymax <= ymin:
#             continue
#
#         score_txt = bb.findtext("score")
#         if score_txt is None:
#             score_txt = obj.findtext("score")
#         try:
#             score = float(score_txt) if score_txt is not None else 1.0
#         except Exception:
#             score = 1.0
#
#         occluded  = _truthy_txt(obj.findtext("occluded")) or _truthy_txt(bb.findtext("occluded"))
#         truncated = _truthy_txt(obj.findtext("truncated")) or _truthy_txt(bb.findtext("truncated"))
#         difficult = _truthy_txt(obj.findtext("difficult")) or _truthy_txt(bb.findtext("difficult"))
#         occluded = occluded or _truthy_txt(obj.findtext("occl")) or _truthy_txt(bb.findtext("occl"))
#
#         visibility = obj.findtext("visibility")
#         try:
#             visibility = float(visibility) if visibility is not None else None
#         except Exception:
#             visibility = None
#
#         cat = alias.get(str(name).strip().lower(), name)
#
#         dets.append({
#             "category": cat,
#             "bbox": [xmin, ymin, xmax, ymax],
#             "score": score,
#             "flags": {
#                 "occluded": bool(occluded),
#                 "truncated": bool(truncated),
#                 "difficult": bool(difficult),
#                 "visibility": visibility
#             }
#         })
#     return dets
#
#
# # --------------------- 严格类别映射 ---------------------
# _ALLOWED_REMAPS_DEFAULT: Dict[str, set] = {
#     "car": {"car", "van", "truck"},
#     "truck": {"bus", "truck", "van", "car"},
#     "no_motor_bike": {"motorcyclist", "bicyclist", "tricyclist", "motorcycle", "bicycle", "no_motor_bike"},
#     "person": {"person"},
# }
#
# def is_allowed_remap(old_cat: str, new_cat: str, allowed_map: Dict[str, set]) -> bool:
#     if not old_cat or not new_cat:
#         return False
#     o = str(old_cat).strip().lower()
#     n = str(new_cat).strip().lower()
#     if o in allowed_map:
#         return n in allowed_map[o]
#     return (o == n)
#
# def pick_best_match(
#     anno_cat: str,
#     anno_box: List[float],
#     dets: List[Dict[str, Any]],
#     alias: Dict[str, str],
#     allowed_map: Dict[str, set],
#     match_by_category: bool = True
# ) -> Tuple[int, float]:
#     """
#     返回 (best_j, best_iou)
#     match_by_category=True 时，会先按 is_allowed_remap(anno_cat, det_cat) 过滤候选
#     """
#     best_j, best_iou = -1, 0.0
#
#     if match_by_category and anno_cat:
#         cands = []
#         for j, d in enumerate(dets):
#             det_cat = _norm_cat(d.get("category", ""), alias)
#             if is_allowed_remap(anno_cat, det_cat, allowed_map):
#                 cands.append((j, d))
#         search = cands if cands else list(enumerate(dets))
#     else:
#         search = list(enumerate(dets))
#
#     for j, d in search:
#         i = iou_xyxy(anno_box, d["bbox"])
#         if i > best_iou:
#             best_iou, best_j = i, j
#     return best_j, best_iou
#
#
# # --------------------- 主流程 ---------------------
# def update_3d_by_xml_map(
#     in_json: str, xml_dir: str, map_json: str, out_json: str,
#     map_key_field: str = "src_path", iou_min: float = 0.30,
#     drop_unmatched: bool = False, drop_no_bbox2d: bool = False,
#     case_insensitive_paths: bool = False, cat_alias_json: str = "",
#     use_strict_remap: bool = True,
#
#     # === 遮挡/可见性过滤开关 ===
#     require_xml_match_to_keep: bool = False,
#     drop_if_xml_occluded: bool = False,
#     occ_fields: Tuple[str, ...] = ("occluded",),
#     min_visible_frac: float = 0.0,
#     visible_frac_on: str = "3d",
#     visibility_threshold: float = -1.0,
#
#     # === 匹配增强 ===
#     match_by_category: bool = True,
#     bbox2d_format: str = "xyxy",
#
#     # === 近距保护 ===
#     keep_near_m: float = 15.0,
#     near_dist_mode: str = "auto",
# ):
#     lower = bool(case_insensitive_paths)
#     alias = load_alias(cat_alias_json)
#
#     dstname2rec = load_mapping(map_json, lower=lower)
#     data = json.load(open(in_json, "r", encoding="utf-8"))
#     images: List[str] = data["images"]
#     annos: List[List[Dict[str, Any]]] = data["annotations"]
#
#     stat = collections.Counter()
#     rename_counter = collections.Counter()
#     blocked_counter = collections.Counter()
#
#     allowed_map = _ALLOWED_REMAPS_DEFAULT
#     occ_fields_set = {x.strip().lower() for x in occ_fields if x}
#
#     # 构建 key->dst_name 索引（一次）
#     key2dst = {}
#     kfield_norm = map_key_field + "_norm"
#     for dn, rec in dstname2rec.items():
#         k = rec.get(kfield_norm, None)
#         if k:
#             key2dst.setdefault(k, dn)
#
#     new_annos: List[List[Dict[str, Any]]] = []
#
#     def keep_override_if_near(a: Dict[str, Any]) -> bool:
#         if (drop_unmatched or require_xml_match_to_keep) and should_keep_near(a, keep_near_m, near_dist_mode):
#             stat["kept_near_override"] += 1
#             return True
#         return False
#
#     for img_path, anns in zip(images, annos):
#         stat["images"] += 1
#         key_img = norm_path(img_path, lower)
#
#         dst_name = key2dst.get(key_img, None)
#         if not dst_name:
#             stat["no_map_hit"] += 1
#             kept = []
#             for a in anns:
#                 stat["instances"] += 1
#                 if require_xml_match_to_keep or drop_unmatched:
#                     if keep_override_if_near(a):
#                         kept.append(a)
#                     else:
#                         stat["dropped_unmatched"] += 1
#                 else:
#                     kept.append(a)
#             new_annos.append(kept if (require_xml_match_to_keep or drop_unmatched) else anns)
#             continue
#
#         xml_name = os.path.splitext(dst_name)[0] + ".xml"
#         xml_path = os.path.join(xml_dir, xml_name)
#         if not os.path.isfile(xml_path):
#             stat["xml_missing"] += 1
#             kept = []
#             for a in anns:
#                 stat["instances"] += 1
#                 if require_xml_match_to_keep or drop_unmatched:
#                     if keep_override_if_near(a):
#                         kept.append(a)
#                     else:
#                         stat["dropped_unmatched"] += 1
#                 else:
#                     kept.append(a)
#             new_annos.append(kept if (require_xml_match_to_keep or drop_unmatched) else anns)
#             continue
#
#         dets = parse_voc_xml(xml_path, alias=alias)
#         if not dets:
#             stat["xml_empty"] += 1
#             kept = []
#             for a in anns:
#                 stat["instances"] += 1
#                 if require_xml_match_to_keep or drop_unmatched:
#                     if keep_override_if_near(a):
#                         kept.append(a)
#                     else:
#                         stat["dropped_unmatched"] += 1
#                 else:
#                     kept.append(a)
#             new_annos.append(kept if (require_xml_match_to_keep or drop_unmatched) else anns)
#             continue
#
#         new_anns_for_img: List[Dict[str, Any]] = []
#         for a in anns:
#             stat["instances"] += 1
#
#             b_raw = a.get("bbox2d", None)
#             b = to_xyxy(b_raw, bbox2d_format)
#
#             if b is None:
#                 if drop_no_bbox2d:
#                     # 近距保护：如果强力删并且近距，就保留
#                     if keep_override_if_near(a):
#                         new_anns_for_img.append(a)
#                     else:
#                         stat["dropped_no_bbox2d"] += 1
#                     continue
#                 new_anns_for_img.append(a)
#                 continue
#
#             old_cat = a.get("category_name", "")
#
#             best_j, best_iou = pick_best_match(
#                 anno_cat=old_cat,
#                 anno_box=b,
#                 dets=dets,
#                 alias=alias,
#                 allowed_map=allowed_map,
#                 match_by_category=match_by_category
#             )
#
#             # 匹配失败
#             if best_j < 0 or best_iou < iou_min:
#                 if drop_unmatched or require_xml_match_to_keep:
#                     if keep_override_if_near(a):
#                         new_anns_for_img.append(a)
#                     else:
#                         stat["dropped_unmatched"] += 1
#                     continue
#                 new_anns_for_img.append(a)
#                 continue
#
#             det = dets[best_j]
#
#             # 1) XML 标志过滤
#             if drop_if_xml_occluded:
#                 flags = det.get("flags", {}) or {}
#                 xml_occ = False
#
#                 if "occluded" in occ_fields_set and bool(flags.get("occluded", False)):
#                     xml_occ = True
#                 if "truncated" in occ_fields_set and bool(flags.get("truncated", False)):
#                     xml_occ = True
#                 if "difficult" in occ_fields_set and bool(flags.get("difficult", False)):
#                     xml_occ = True
#
#                 vis = flags.get("visibility", None)
#                 if vis is not None and visibility_threshold >= 0.0 and vis < visibility_threshold:
#                     xml_occ = True
#
#                 if xml_occ:
#                     # 近距保护
#                     if keep_override_if_near(a):
#                         new_anns_for_img.append(a)
#                     else:
#                         stat["dropped_xml_occluded"] += 1
#                     continue
#
#             # 2) 可见比例过滤（可选）
#             if min_visible_frac > 0.0:
#                 inter = inter_area(b, det["bbox"])
#                 if visible_frac_on == "3d":
#                     denom = box_area(b)
#                 elif visible_frac_on == "xml":
#                     denom = box_area(det["bbox"])
#                 else:
#                     denom = box_area(b) + box_area(det["bbox"]) - inter
#                 frac = (inter / denom) if denom > 0 else 0.0
#                 if frac < min_visible_frac:
#                     # 近距保护
#                     if keep_override_if_near(a):
#                         new_anns_for_img.append(a)
#                     else:
#                         stat["dropped_low_visible_frac"] += 1
#                     continue
#
#             # 类别改名（受严格映射约束）
#             new_cat = _norm_cat(det.get("category", ""), alias)
#             if new_cat and old_cat and new_cat != old_cat:
#                 if use_strict_remap:
#                     if is_allowed_remap(old_cat, new_cat, allowed_map):
#                         a["category_name"] = new_cat
#                         rename_counter[(old_cat, new_cat)] += 1
#                         stat["renamed"] += 1
#                     else:
#                         blocked_counter[(old_cat, new_cat)] += 1
#                 else:
#                     a["category_name"] = new_cat
#                     rename_counter[(old_cat, new_cat)] += 1
#                     stat["renamed"] += 1
#
#             stat["matched"] += 1
#             new_anns_for_img.append(a)
#
#         new_annos.append(new_anns_for_img)
#
#     data["annotations"] = new_annos
#     with open(out_json, "w", encoding="utf-8") as f:
#         json.dump(data, f, ensure_ascii=False)
#
#     # 报告
#     print("\n[UPDATE SUMMARY]")
#     print(f"  images processed         : {stat['images']}")
#     print(f"  instances seen           : {stat['instances']}")
#     print(f"  kept near override       : {stat['kept_near_override']}")
#     print(f"  map no-hit images        : {stat['no_map_hit']}")
#     print(f"  xml missing images       : {stat['xml_missing']}")
#     print(f"  xml empty images         : {stat['xml_empty']}")
#     print(f"  matched instances        : {stat['matched']}")
#     print(f"  renamed instances        : {stat['renamed']}")
#     print(f"  dropped unmatched        : {stat['dropped_unmatched']}")
#     print(f"  dropped no bbox2d        : {stat['dropped_no_bbox2d']}")
#     print(f"  dropped xml occluded     : {stat['dropped_xml_occluded']}")
#     print(f"  dropped low visible frac : {stat['dropped_low_visible_frac']}")
#     if rename_counter:
#         print("  top renames:")
#         for (o, n), c in rename_counter.most_common(20):
#             print(f"    {o} -> {n}: {c}")
#     if blocked_counter:
#         print("  blocked renames (by strict rules):")
#         for (o, n), c in blocked_counter.most_common(20):
#             print(f"    {o} -/-> {n}: {c}")
#
#
# def main():
#     ap = argparse.ArgumentParser("Update 3D JSON using XML with strict remap + filtering + keep-near override.")
#     ap.add_argument("--in_json", required=True)
#     ap.add_argument("--xml_dir", required=True)
#     ap.add_argument("--map_json", required=True)
#     ap.add_argument("--out_json", required=True)
#     ap.add_argument("--map_key_field", choices=["src_path", "dst_path"], default="src_path")
#     ap.add_argument("--iou_min", type=float, default=0.30)
#     ap.add_argument("--drop_unmatched", action="store_true")
#     ap.add_argument("--drop_no_bbox2d", action="store_true")
#     ap.add_argument("--case_insensitive_paths", action="store_true")
#     ap.add_argument("--cat_alias_json", default="")
#     ap.add_argument("--no_strict_remap", action="store_true", help="关闭严格类别映射（默认开启严格映射）")
#
#     # 遮挡/可见性过滤
#     ap.add_argument("--require_xml_match_to_keep", action="store_true")
#     ap.add_argument("--drop_if_xml_occluded", action="store_true")
#     ap.add_argument("--occ_fields", default="occluded",
#                     help="哪些 XML 标志算遮挡：occluded,truncated,difficult（默认 occluded）")
#     ap.add_argument("--min_visible_frac", type=float, default=0.0)
#     ap.add_argument("--visible_frac_on", choices=["3d", "xml", "union"], default="3d")
#     ap.add_argument("--visibility_threshold", type=float, default=-1.0)
#
#     # 匹配/框格式
#     ap.add_argument("--no_match_by_category", action="store_true", help="关闭按类别筛候选（不推荐）")
#     ap.add_argument("--bbox2d_format", choices=["auto", "xyxy", "xywh"], default="xyxy")
#
#     # 近距保护
#     ap.add_argument("--keep_near_m", type=float, default=15.0,
#                     help="强力过滤时，距离本车<=该阈值(m)的目标强制保留；<=0 表示关闭")
#     ap.add_argument("--near_dist_mode", choices=["auto", "ego_xy", "ego_xyz", "cam_z", "cam_xyz"], default="auto",
#                     help="距离解析模式：auto=distance字段->ego_xy->cam_z")
#
#     args = ap.parse_args()
#     occ_fields = tuple([x.strip() for x in args.occ_fields.split(",") if x.strip()])
#
#     update_3d_by_xml_map(
#         in_json=args.in_json,
#         xml_dir=args.xml_dir,
#         map_json=args.map_json,
#         out_json=args.out_json,
#         map_key_field=args.map_key_field,
#         iou_min=args.iou_min,
#         drop_unmatched=args.drop_unmatched,
#         drop_no_bbox2d=args.drop_no_bbox2d,
#         case_insensitive_paths=args.case_insensitive_paths,
#         cat_alias_json=args.cat_alias_json,
#         use_strict_remap=not args.no_strict_remap,
#
#         require_xml_match_to_keep=args.require_xml_match_to_keep,
#         drop_if_xml_occluded=args.drop_if_xml_occluded,
#         occ_fields=occ_fields,
#         min_visible_frac=args.min_visible_frac,
#         visible_frac_on=args.visible_frac_on,
#         visibility_threshold=args.visibility_threshold,
#
#         match_by_category=(not args.no_match_by_category),
#         bbox2d_format=args.bbox2d_format,
#
#         keep_near_m=args.keep_near_m,
#         near_dist_mode=args.near_dist_mode,
#     )
#
# if __name__ == "__main__":
#     main()


#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
用 XML 预标注更新 3D JSON（无 map 版本）：
- XML 文件名由图片路径直接推导：{xml_dir}/{cam}_{img_stem}.xml
  例如：
    .../images/cam9/1755694751710006.jpg -> xml_dir/cam9_1755694751710006.xml
- 支持 bbox2d 为 xywh/xyxy/auto
- 匹配 XML 时按类别/允许映射先筛候选，降低错配误过滤
- 支持遮挡标志过滤（occluded/truncated/difficult/visibility），可配置 occ_fields
- 主要目的：
    1) 用 xml 的类别更新 json 的 category_name
    2) 过滤未匹配的 3D 标注框（drop_unmatched / require_xml_match_to_keep）
"""

import os
import re
import json
import argparse
import collections
import math
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Any, Tuple, Optional


# --------------------- 基础工具 ---------------------
def box_area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])

def inter_area(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    return max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)

def iou_xyxy(a, b) -> float:
    inter = inter_area(a, b)
    union = box_area(a) + box_area(b) - inter
    return float(inter / union) if union > 0 else 0.0

def _norm_cat(cat: str, alias: Dict[str, str]) -> str:
    if not cat:
        return cat
    lk = str(cat).strip().lower()
    return alias.get(lk, cat)

def load_alias(path: str) -> Dict[str, str]:
    if not path:
        return {}
    mp = json.load(open(path, "r", encoding="utf-8"))
    return {str(k).strip().lower(): str(v).strip() for k, v in mp.items()}


# --------------------- bbox2d 格式修复 ---------------------
def to_xyxy(b: List[float], fmt: str) -> Optional[List[float]]:
    """
    fmt:
      - xyxy: [x1,y1,x2,y2]
      - xywh: [x,y,w,h]
      - auto: 若看起来像 xywh 则转，否则当 xyxy
    """
    if b is None or len(b) != 4:
        return None
    x1, y1, x2, y2 = map(float, b)

    def valid_xyxy(bb):
        return bb[2] > bb[0] and bb[3] > bb[1]

    if fmt == "xyxy":
        bb = [x1, y1, x2, y2]
        return bb if valid_xyxy(bb) else None

    if fmt == "xywh":
        bb = [x1, y1, x1 + x2, y1 + y2]
        return bb if valid_xyxy(bb) else None

    # auto
    guess_xywh = (x2 <= x1) or (y2 <= y1)
    if guess_xywh:
        bb = [x1, y1, x1 + x2, y1 + y2]
        if valid_xyxy(bb):
            return bb
    bb = [x1, y1, x2, y2]
    return bb if valid_xyxy(bb) else None


# --------------------- XML 名称推导（无 map） ---------------------
_CAM_RE = re.compile(r"(?:^|[\\/])cam(\d+)(?:[\\/]|$)", re.IGNORECASE)

def extract_cam_from_img_path(img_path: str) -> Optional[str]:
    # 兼容 windows/linux 分隔符
    m = _CAM_RE.search(img_path)
    if not m:
        return None
    return f"cam{m.group(1)}"

def build_xml_path(xml_dir: str, img_path: str) -> Optional[str]:
    """
    .../images/cam9/1755694751710006.jpg -> xml_dir/cam9_1755694751710006.xml
    """
    cam = extract_cam_from_img_path(img_path)
    if cam is None:
        return None
    stem = os.path.splitext(os.path.basename(img_path))[0]
    return os.path.join(xml_dir, f"{cam}_{stem}.xml")


# --------------------- 解析 XML（含遮挡标志） ---------------------
def _truthy_txt(x: str) -> bool:
    if x is None:
        return False
    t = str(x).strip().lower()
    if t in {"1", "true", "yes", "y", "t"}:
        return True
    try:
        v = float(t)
        return v != 0.0
    except Exception:
        return False

def parse_voc_xml(xml_path: str, alias: Dict[str, str]) -> List[Dict[str, Any]]:
    """
    返回 det 列表，每个 det:
      {
        category, bbox[x1,y1,x2,y2], score,
        flags: {occluded:bool, truncated:bool, difficult:bool, visibility:float or None}
      }
    """
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except Exception:
        return []

    dets = []
    for obj in root.findall("object"):
        name = obj.findtext("name")
        bb = obj.find("bndbox")
        if name is None or bb is None:
            continue
        try:
            xmin = float(bb.findtext("xmin")); ymin = float(bb.findtext("ymin"))
            xmax = float(bb.findtext("xmax")); ymax = float(bb.findtext("ymax"))
        except Exception:
            continue
        if xmax <= xmin or ymax <= ymin:
            continue

        score_txt = bb.findtext("score")
        if score_txt is None:
            score_txt = obj.findtext("score")
        try:
            score = float(score_txt) if score_txt is not None else 1.0
        except Exception:
            score = 1.0

        occluded  = _truthy_txt(obj.findtext("occluded")) or _truthy_txt(bb.findtext("occluded"))
        truncated = _truthy_txt(obj.findtext("truncated")) or _truthy_txt(bb.findtext("truncated"))
        difficult = _truthy_txt(obj.findtext("difficult")) or _truthy_txt(bb.findtext("difficult"))
        occluded = occluded or _truthy_txt(obj.findtext("occl")) or _truthy_txt(bb.findtext("occl"))

        visibility = obj.findtext("visibility")
        try:
            visibility = float(visibility) if visibility is not None else None
        except Exception:
            visibility = None

        cat = alias.get(str(name).strip().lower(), name)

        dets.append({
            "category": cat,
            "bbox": [xmin, ymin, xmax, ymax],
            "score": score,
            "flags": {
                "occluded": bool(occluded),
                "truncated": bool(truncated),
                "difficult": bool(difficult),
                "visibility": visibility
            }
        })
    return dets


# --------------------- 严格类别映射 ---------------------
_ALLOWED_REMAPS_DEFAULT: Dict[str, set] = {
    "car": {"car", "van", "truck"},
    "truck": {"bus", "truck", "van", "car"},
    "no_motor_bike": {"motorcyclist", "bicyclist", "tricyclist", "motorcycle", "bicycle", "no_motor_bike"},
    "person": {"person"},
}

def is_allowed_remap(old_cat: str, new_cat: str, allowed_map: Dict[str, set]) -> bool:
    if not old_cat or not new_cat:
        return False
    o = str(old_cat).strip().lower()
    n = str(new_cat).strip().lower()
    if o in allowed_map:
        return n in allowed_map[o]
    return (o == n)

def pick_best_match(
    anno_cat: str,
    anno_box: List[float],
    dets: List[Dict[str, Any]],
    alias: Dict[str, str],
    allowed_map: Dict[str, set],
    match_by_category: bool = True
) -> Tuple[int, float]:
    """
    返回 (best_j, best_iou)
    match_by_category=True 时，会先按 is_allowed_remap(anno_cat, det_cat) 过滤候选
    """
    best_j, best_iou = -1, 0.0

    if match_by_category and anno_cat:
        cands = []
        for j, d in enumerate(dets):
            det_cat = _norm_cat(d.get("category", ""), alias)
            if is_allowed_remap(anno_cat, det_cat, allowed_map):
                cands.append((j, d))
        search = cands if cands else list(enumerate(dets))
    else:
        search = list(enumerate(dets))

    for j, d in search:
        i = iou_xyxy(anno_box, d["bbox"])
        if i > best_iou:
            best_iou, best_j = i, j
    return best_j, best_iou


# --------------------- 主流程（无 map） ---------------------
def update_3d_by_xml_nomap(
    in_json: str,
    xml_dir: str,
    out_json: str,
    iou_min: float = 0.30,
    drop_unmatched: bool = False,
    drop_no_bbox2d: bool = False,
    cat_alias_json: str = "",
    use_strict_remap: bool = True,

    # 遮挡/可见性过滤
    require_xml_match_to_keep: bool = False,
    drop_if_xml_occluded: bool = False,
    occ_fields: Tuple[str, ...] = ("occluded",),
    min_visible_frac: float = 0.0,
    visible_frac_on: str = "3d",
    visibility_threshold: float = -1.0,

    # 匹配增强
    match_by_category: bool = True,
    bbox2d_format: str = "xyxy",
    workers: int = 1,
):
    alias = load_alias(cat_alias_json)

    data = json.load(open(in_json, "r", encoding="utf-8"))
    images: List[str] = data["images"]
    annos: List[List[Dict[str, Any]]] = data["annotations"]

    stat = collections.Counter()
    rename_counter = collections.Counter()
    blocked_counter = collections.Counter()

    allowed_map = _ALLOWED_REMAPS_DEFAULT
    occ_fields_set = {x.strip().lower() for x in occ_fields if x}

    def process_one_image(item) -> Tuple[List[Dict[str, Any]], collections.Counter, collections.Counter, collections.Counter]:
        img_path, anns = item
        local_stat = collections.Counter()
        local_rename_counter = collections.Counter()
        local_blocked_counter = collections.Counter()

        local_stat["images"] += 1

        xml_path = build_xml_path(xml_dir, img_path)
        if (xml_path is None) or (not os.path.isfile(xml_path)):
            local_stat["xml_missing"] += 1
            if require_xml_match_to_keep or drop_unmatched:
                # 强力模式：没有 xml 视为无法匹配，全部丢弃
                local_stat["dropped_unmatched"] += len(anns)
                return [], local_stat, local_rename_counter, local_blocked_counter
            else:
                local_stat["instances"] += len(anns)
                return anns, local_stat, local_rename_counter, local_blocked_counter

        dets = parse_voc_xml(xml_path, alias=alias)
        if not dets:
            local_stat["xml_empty"] += 1
            if require_xml_match_to_keep or drop_unmatched:
                local_stat["dropped_unmatched"] += len(anns)
                return [], local_stat, local_rename_counter, local_blocked_counter
            else:
                local_stat["instances"] += len(anns)
                return anns, local_stat, local_rename_counter, local_blocked_counter

        new_anns_for_img: List[Dict[str, Any]] = []
        for a in anns:
            local_stat["instances"] += 1

            b_raw = a.get("bbox2d", None)
            b = to_xyxy(b_raw, bbox2d_format)

            if b is None:
                if drop_no_bbox2d:
                    local_stat["dropped_no_bbox2d"] += 1
                    continue
                new_anns_for_img.append(a)
                continue

            old_cat = a.get("category_name", "")

            best_j, best_iou = pick_best_match(
                anno_cat=old_cat,
                anno_box=b,
                dets=dets,
                alias=alias,
                allowed_map=allowed_map,
                match_by_category=match_by_category
            )

            # 匹配失败
            if best_j < 0 or best_iou < iou_min:
                if drop_unmatched or require_xml_match_to_keep:
                    local_stat["dropped_unmatched"] += 1
                    continue
                new_anns_for_img.append(a)
                continue

            det = dets[best_j]

            # 1) XML 标志过滤
            if drop_if_xml_occluded:
                flags = det.get("flags", {}) or {}
                xml_occ = False

                if "occluded" in occ_fields_set and bool(flags.get("occluded", False)):
                    xml_occ = True
                if "truncated" in occ_fields_set and bool(flags.get("truncated", False)):
                    xml_occ = True
                if "difficult" in occ_fields_set and bool(flags.get("difficult", False)):
                    xml_occ = True

                vis = flags.get("visibility", None)
                if vis is not None and visibility_threshold >= 0.0 and vis < visibility_threshold:
                    xml_occ = True

                if xml_occ:
                    local_stat["dropped_xml_occluded"] += 1
                    continue

            # 2) 可见比例过滤（可选）
            if min_visible_frac > 0.0:
                inter = inter_area(b, det["bbox"])
                if visible_frac_on == "3d":
                    denom = box_area(b)
                elif visible_frac_on == "xml":
                    denom = box_area(det["bbox"])
                else:
                    denom = box_area(b) + box_area(det["bbox"]) - inter
                frac = (inter / denom) if denom > 0 else 0.0
                if frac < min_visible_frac:
                    local_stat["dropped_low_visible_frac"] += 1
                    continue

            # 类别改名（受严格映射约束）
            new_cat = _norm_cat(det.get("category", ""), alias)
            if new_cat and old_cat and new_cat != old_cat:
                if use_strict_remap:
                    if is_allowed_remap(old_cat, new_cat, allowed_map):
                        a["category_name"] = new_cat
                        local_rename_counter[(old_cat, new_cat)] += 1
                        local_stat["renamed"] += 1
                    else:
                        local_blocked_counter[(old_cat, new_cat)] += 1
                else:
                    a["category_name"] = new_cat
                    local_rename_counter[(old_cat, new_cat)] += 1
                    local_stat["renamed"] += 1

            local_stat["matched"] += 1
            new_anns_for_img.append(a)

        return new_anns_for_img, local_stat, local_rename_counter, local_blocked_counter

    items = list(zip(images, annos))
    workers = max(1, int(workers or 1))
    if workers == 1:
        results = [process_one_image(item) for item in items]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(process_one_image, items))

    new_annos: List[List[Dict[str, Any]]] = []
    for anns_new, local_stat, local_rename_counter, local_blocked_counter in results:
        new_annos.append(anns_new)
        stat.update(local_stat)
        rename_counter.update(local_rename_counter)
        blocked_counter.update(local_blocked_counter)

    data["annotations"] = new_annos
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)

    # 报告
    print("\n[UPDATE SUMMARY]")
    print(f"  images processed         : {stat['images']}")
    print(f"  instances seen           : {stat['instances']}")
    print(f"  xml missing images       : {stat['xml_missing']}")
    print(f"  xml empty images         : {stat['xml_empty']}")
    print(f"  matched instances        : {stat['matched']}")
    print(f"  renamed instances        : {stat['renamed']}")
    print(f"  dropped unmatched        : {stat['dropped_unmatched']}")
    print(f"  dropped no bbox2d        : {stat['dropped_no_bbox2d']}")
    print(f"  dropped xml occluded     : {stat['dropped_xml_occluded']}")
    print(f"  dropped low visible frac : {stat['dropped_low_visible_frac']}")
    if rename_counter:
        print("  top renames:")
        for (o, n), c in rename_counter.most_common(20):
            print(f"    {o} -> {n}: {c}")
    if blocked_counter:
        print("  blocked renames (by strict rules):")
        for (o, n), c in blocked_counter.most_common(20):
            print(f"    {o} -/-> {n}: {c}")


def main():
    ap = argparse.ArgumentParser("Update 3D JSON using XML (no map version).")
    ap.add_argument("--in_json", required=True)
    ap.add_argument("--xml_dir", required=True)
    ap.add_argument("--out_json", required=True)
    ap.add_argument("--iou_min", type=float, default=0.30)
    ap.add_argument("--drop_unmatched", action="store_true")
    ap.add_argument("--drop_no_bbox2d", action="store_true")
    ap.add_argument("--cat_alias_json", default="")
    ap.add_argument("--no_strict_remap", action="store_true", help="关闭严格类别映射（默认开启严格映射）")

    # 遮挡/可见性过滤
    ap.add_argument("--require_xml_match_to_keep", action="store_true")
    ap.add_argument("--drop_if_xml_occluded", action="store_true")
    ap.add_argument("--occ_fields", default="occluded",
                    help="哪些 XML 标志算遮挡：occluded,truncated,difficult（默认 occluded）")
    ap.add_argument("--min_visible_frac", type=float, default=0.0)
    ap.add_argument("--visible_frac_on", choices=["3d", "xml", "union"], default="3d")
    ap.add_argument("--visibility_threshold", type=float, default=-1.0)

    # 匹配/框格式
    ap.add_argument("--no_match_by_category", action="store_true", help="关闭按类别筛候选（不推荐）")
    ap.add_argument("--bbox2d_format", choices=["auto", "xyxy", "xywh"], default="xyxy")
    ap.add_argument("--workers", type=int, default=1, help="并行处理图片的线程数")

    args = ap.parse_args()
    occ_fields = tuple([x.strip() for x in args.occ_fields.split(",") if x.strip()])

    update_3d_by_xml_nomap(
        in_json=args.in_json,
        xml_dir=args.xml_dir,
        out_json=args.out_json,
        iou_min=args.iou_min,
        drop_unmatched=args.drop_unmatched,
        drop_no_bbox2d=args.drop_no_bbox2d,
        cat_alias_json=args.cat_alias_json,
        use_strict_remap=not args.no_strict_remap,

        require_xml_match_to_keep=args.require_xml_match_to_keep,
        drop_if_xml_occluded=args.drop_if_xml_occluded,
        occ_fields=occ_fields,
        min_visible_frac=args.min_visible_frac,
        visible_frac_on=args.visible_frac_on,
        visibility_threshold=args.visibility_threshold,

        match_by_category=(not args.no_match_by_category),
        bbox2d_format=args.bbox2d_format,
        workers=args.workers,
    )

if __name__ == "__main__":
    main()


