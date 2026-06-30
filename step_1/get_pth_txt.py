#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import argparse

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/ground_truth_data/260320_14",
                    help="根目录：包含很多子目录的路径")
    ap.add_argument("--out", default="dir_list.txt",
                    help="输出txt文件路径")
    ap.add_argument("--sort", action="store_true",
                    help="按名称排序输出（默认不排序）")
    args = ap.parse_args()

    root = os.path.abspath(args.root)

    if not os.path.isdir(root):
        raise FileNotFoundError(f"root not exists or not a dir: {root}")

    # 只取一级子目录（跳过 lost+found 等，且需含 parsed_data/ 与 output/）
    skip_names = {"lost+found", ".", ".."}
    subdirs = []
    with os.scandir(root) as it:
        for e in it:
            if not e.is_dir(follow_symlinks=False):
                continue
            if e.name in skip_names or e.name.startswith("."):
                continue
            clip = os.path.join(root, e.name)
            if os.path.isdir(os.path.join(clip, "parsed_data")) and os.path.isdir(os.path.join(clip, "output")):
                subdirs.append(e.name)

    if args.sort:
        subdirs.sort()

    lines = [os.path.join(root, d) + " \\" for d in subdirs]

    # 写文件
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))

    print(f"[OK] wrote {len(lines)} lines -> {args.out}")

if __name__ == "__main__":
    main()
