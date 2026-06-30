#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 pipeline 配置的 data_root 中选取 1 个 clip，保存到当前目录下的测试批次文件夹，
并可选直接运行 run_all.py。

用法:
  # 列出可用 clip
  python prepare_one_clip_test.py --list

  # 取第 1 个 clip（默认软链），保存到 ./test_one_clip/
  python prepare_one_clip_test.py

  # 指定 clip 名称并跑流水线
  python prepare_one_clip_test.py --clip-name JNLTAxMQ==_2025_08_29_15_01_23_500 --run

  # 复制而非软链（数据会占双倍空间，但更独立）
  python prepare_one_clip_test.py --index 0 --copy --run
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_config(config_path: Path) -> dict:
    with open(config_path, encoding="utf-8") as f:
        return json.load(f)


def list_clip_dirs(data_root: Path):
    if not data_root.is_dir():
        raise FileNotFoundError(f"data_root 不存在: {data_root}")
    clips = sorted(
        p for p in data_root.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )
    return clips


def clip_health(clip_path: Path) -> tuple:
    """返回 (ok, 说明)。"""
    parsed = clip_path / "parsed_data"
    lidar_glob = list(clip_path.glob("output/*/3D_OD/lidar/*.json"))
    if parsed.is_dir() and lidar_glob:
        return True, f"parsed_data + {len(lidar_glob)} lidar json"
    if parsed.is_dir():
        return True, "有 parsed_data（lidar 标注未检测到，Step2 可能为空）"
    if lidar_glob:
        return False, "缺 parsed_data"
    return False, "缺 parsed_data 与 lidar 标注"


def pick_clip(clips, data_root, index=None, clip_name=None) -> Path:
    if not clips:
        sys.exit(f"[ERROR] {data_root} 下没有 clip 子目录")
    if clip_name:
        for c in clips:
            if c.name == clip_name:
                return c
        names = "\n  ".join(c.name for c in clips[:20])
        extra = f"\n  ... 共 {len(clips)} 个" if len(clips) > 20 else ""
        sys.exit(f"[ERROR] 未找到 clip: {clip_name}\n可选（前 20）:\n  {names}{extra}")
    idx = 0 if index is None else int(index)
    if idx < 0 or idx >= len(clips):
        sys.exit(f"[ERROR] index={idx} 越界，共 {len(clips)} 个 clip（0~{len(clips)-1}）")
    return clips[idx]


def install_clip(src_clip: Path, dst_root: Path, use_copy: bool) -> Path:
    """在 dst_root 下放置单个 clip，返回 clip 目标路径。"""
    dst_root.mkdir(parents=True, exist_ok=True)
    dst_clip = dst_root / src_clip.name
    if dst_clip.exists() or dst_clip.is_symlink():
        if dst_clip.is_symlink() or dst_clip.is_dir():
            if not use_copy and dst_clip.is_symlink():
                if os.path.realpath(dst_clip) == os.path.realpath(src_clip):
                    print(f"[SKIP] 已存在且指向同一 clip: {dst_clip}")
                    return dst_clip
            if dst_clip.is_symlink():
                dst_clip.unlink()
            elif dst_clip.is_dir() and not use_copy:
                shutil.rmtree(dst_clip)
            elif dst_clip.is_dir() and use_copy:
                shutil.rmtree(dst_clip)
        else:
            dst_clip.unlink()

    if use_copy:
        print(f"[COPY] {src_clip} -> {dst_clip}")
        shutil.copytree(src_clip, dst_clip, symlinks=True)
    else:
        print(f"[LINK] {src_clip} -> {dst_clip}")
        os.symlink(src_clip.resolve(), dst_clip, target_is_directory=True)
    return dst_clip


def write_meta(out_dir: Path, meta: dict):
    meta_path = out_dir / "test_clip_meta.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"[OK] 元信息 -> {meta_path}")


def run_pipeline(test_data_root: Path, config_path: Path, python_exe: str):
    cmd = [python_exe, str(ROOT / "run_all.py"), str(test_data_root), str(config_path)]
    print("[RUN]", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def parse_args():
    ap = argparse.ArgumentParser(description="截取 1 个 clip 到当前目录并可选跑 run_all")
    ap.add_argument(
        "--config",
        default=str(ROOT / "pipeline_config.json"),
        help="pipeline 配置文件",
    )
    ap.add_argument(
        "--data-root",
        default="",
        help="覆盖 config 中的 data_root（留空则用 config）",
    )
    ap.add_argument(
        "--out-dir",
        default="",
        help="测试批次目录，默认 ./test_one_clip（相对当前工作目录）",
    )
    ap.add_argument("--list", action="store_true", help="列出 data_root 下所有 clip 后退出")
    ap.add_argument("--index", type=int, default=0, help="选取第几个 clip（0 起，默认 0）")
    ap.add_argument("--clip-name", default="", help="按 clip 目录名精确选取（优先于 --index）")
    ap.add_argument(
        "--copy",
        action="store_true",
        help="复制 clip（默认软链，不占额外空间）",
    )
    ap.add_argument("--run", action="store_true", help="准备完成后立即运行 run_all.py")
    ap.add_argument(
        "--python",
        default="",
        help="Python 解释器（留空则用 config 里的 python 字段）",
    )
    return ap.parse_args()


def main():
    args = parse_args()
    config_path = Path(args.config).resolve()
    if not config_path.is_file():
        sys.exit(f"[ERROR] 配置文件不存在: {config_path}")

    cfg = load_config(config_path)
    data_root = Path(args.data_root or cfg.get("data_root", "")).expanduser().resolve()
    if not data_root.is_dir():
        sys.exit(f"[ERROR] data_root 不存在: {data_root}")

    clips = list_clip_dirs(data_root)

    if args.list:
        print(f"data_root: {data_root}")
        print(f"共 {len(clips)} 个 clip:\n")
        for i, c in enumerate(clips):
            ok, msg = clip_health(c)
            flag = "OK" if ok else "WARN"
            print(f"  [{i:4d}] [{flag}] {c.name}  ({msg})")
        return

    clip_src = pick_clip(clips, data_root, index=args.index, clip_name=args.clip_name or None)
    ok, health_msg = clip_health(clip_src)
    if not ok:
        print(f"[WARN] 选中 clip 可能不完整: {health_msg}")

    batch_id = data_root.name
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else Path.cwd() / "test_one_clip"
    out_dir = out_dir.resolve()

    dst_clip = install_clip(clip_src, out_dir, use_copy=args.copy)

    meta = {
        "source_data_root": str(data_root),
        "source_batch_id": batch_id,
        "source_clip": str(clip_src),
        "source_clip_name": clip_src.name,
        "test_data_root": str(out_dir),
        "method": "copy" if args.copy else "symlink",
        "health": health_msg,
        "run_command": f"python run_all.py {out_dir} {config_path}",
    }
    write_meta(out_dir, meta)

    print()
    print("========== 测试批次已就绪 ==========")
    print(f"  源 batch   : {data_root}")
    print(f"  选中 clip  : {clip_src.name}")
    print(f"  测试目录   : {out_dir}")
    print(f"  运行命令   : cd {ROOT} && python run_all.py {out_dir} {config_path}")
    print()

    if args.run:
        py = args.python or cfg.get("python", "python")
        run_pipeline(out_dir, config_path, py)


if __name__ == "__main__":
    main()
