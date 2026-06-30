#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 JSON 的 images 列表中复制图片到 out_dir，并在复制时直接生成最终文件名：
  camX_原始文件名(来自JSON路径basename)

特性：
- 目标已存在：跳过（不会重复复制）
- 只复制缺失的图片（dst不存在且src存在）
- 支持 JSON 内相对路径：可用 --images_root 指定根目录
- 可选导出：原图绝对路径清单、目标图绝对路径清单
- 可选 --clean 清空输出目录（危险）
- 可选 --dry_run 只打印计划不执行
"""

import os
import json
import argparse
import shutil
import re
import hashlib


def abs_path(p: str, images_root: str = "") -> str:
    """如果 p 是相对路径，则用 images_root 拼成绝对路径"""
    p = str(p)
    if os.path.isabs(p):
        return p
    return os.path.abspath(os.path.join(images_root, p))


def extract_cam_from_path(path: str):
    m = re.search(r"[\\/](cam\d+)[\\/]", str(path))
    if m:
        return m.group(1)
    return None


def fallback_name(idx: int, json_path: str, src_path: str) -> str:
    """
    如果无法提取 cam，则退回到稳定不冲突的命名方式
    """
    base = os.path.basename(str(json_path)) or os.path.basename(str(src_path))
    stem, ext = os.path.splitext(base)
    h = hashlib.md5((str(json_path) + "|" + str(src_path)).encode("utf-8")).hexdigest()[:8]
    if not ext:
        ext = ".jpg"
    return f"{idx:07d}_{stem}_{h}{ext}"


def build_dst_name(idx: int, json_path: str, src_path: str) -> str:
    """
    生成最终目标文件名：
      camX_原始文件名(来自json_path的basename)
    如果提取不到 cam，使用 fallback
    """
    cam = extract_cam_from_path(json_path)
    if not cam:
        # 也尝试从源路径里提取一次
        cam = extract_cam_from_path(src_path)

    if cam:
        original_filename = os.path.basename(str(json_path))
        if original_filename:
            return f"{cam}_{original_filename}"

    return fallback_name(idx, json_path, src_path)


def main():
    ap = argparse.ArgumentParser(description="从 JSON 的 images 列表复制图片到指定目录，并直接按规则命名")
    ap.add_argument("--json", required=True, help="JSON 文件路径（包含 'images': [...]）")
    ap.add_argument("--out_dir", required=True, help="图片拷贝输出目录")
    ap.add_argument("--images_root", default="", help="JSON 中是相对路径时的根目录")
    ap.add_argument("--max_num", type=int, default=0, help="只复制前 N 张(按成功复制计数)，0 表示不限制")
    ap.add_argument("--clean", action="store_true", help="(危险) 先清空 out_dir")
    ap.add_argument("--dry_run", action="store_true", help="只显示复制计划，不实际执行")
    ap.add_argument("--list_abs", default="", help="(可选) 导出原始图片绝对路径清单 txt")
    ap.add_argument("--list_dst", default="", help="(可选) 导出目标图片绝对路径清单 txt")
    args = ap.parse_args()

    # 读取 JSON
    with open(args.json, "r", encoding="utf-8") as f:
        data = json.load(f)

    if "images" not in data or not isinstance(data["images"], list):
        raise ValueError("JSON 中缺少 'images' 列表")

    os.makedirs(args.out_dir, exist_ok=True)

    # 可选：清空 out_dir
    if args.clean and not args.dry_run:
        for name in os.listdir(args.out_dir):
            p = os.path.join(args.out_dir, name)
            try:
                if os.path.isfile(p):
                    os.unlink(p)
            except Exception:
                pass

    list_abs_f = open(args.list_abs, "w", encoding="utf-8") if args.list_abs else None
    list_dst_f = open(args.list_dst, "w", encoding="utf-8") if args.list_dst else None

    total = 0
    copied = 0
    missing_src = 0
    existed_dst = 0
    conflict = 0
    planned = 0

    # 为了更快判断是否已存在
    try:
        existing_names = set(os.listdir(args.out_dir))
    except Exception:
        existing_names = set()

    for idx, img in enumerate(data["images"], start=1):
        if args.max_num > 0 and copied >= args.max_num:
            break

        total += 1
        json_path = str(img)
        src = abs_path(json_path, args.images_root)

        if not os.path.exists(src):
            missing_src += 1
            continue

        dst_name = build_dst_name(idx, json_path, src)
        dst = os.path.join(args.out_dir, dst_name)

        # 如果 dst 已存在：跳过
        if dst_name in existing_names or os.path.exists(dst):
            existed_dst += 1
            if list_abs_f:
                list_abs_f.write(os.path.abspath(src) + "\n")
            if list_dst_f:
                list_dst_f.write(os.path.abspath(dst) + "\n")
            continue

        # 防止同一轮里命名重复（极少，但做一下保护）
        if dst_name in existing_names:
            conflict += 1
            continue

        print(f"[{idx:07d}] COPY: {src} -> {dst_name}")
        planned += 1

        if not args.dry_run:
            try:
                shutil.copy2(src, dst)
                copied += 1
                existing_names.add(dst_name)
            except Exception as e:
                print(f"  错误: 复制失败: {e}")
                conflict += 1
                continue
        else:
            # dry_run 也当作“计划成功”展示，但不计入 copied
            pass

        if list_abs_f:
            list_abs_f.write(os.path.abspath(src) + "\n")
        if list_dst_f:
            list_dst_f.write(os.path.abspath(dst) + "\n")

    if list_abs_f:
        list_abs_f.close()
    if list_dst_f:
        list_dst_f.close()

    print("====== DONE ======")
    print(f"JSON 记录数      : {total}")
    if args.dry_run:
        print(f"[模拟模式] 计划复制 : {planned}")
    else:
        print(f"成功拷贝        : {copied}")
    print(f"目标已存在跳过  : {existed_dst}")
    print(f"源文件缺失      : {missing_src}")
    print(f"冲突/失败       : {conflict}")
    print(f"输出目录        : {args.out_dir}")
    if args.list_abs:
        print(f"原图列表        : {args.list_abs}")
    if args.list_dst:
        print(f"目标图列表      : {args.list_dst}")


if __name__ == "__main__":
    main()
