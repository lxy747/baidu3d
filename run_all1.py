#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""百度 3D 数据流水线 — Step1~6 串联。用法: python run_all.py [config.json|data_root]"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CODE_DIR = ROOT / "code"
CALIB_MONTH_DAY_CUTOFF = (12, 10)
CALIB_BEFORE = ROOT / "step_2" / "new_calib_template.json"
CALIB_AFTER = ROOT / "step_2" / "new_calib_template_1210.json"


def parse_args(argv):
    config = ROOT / "pipeline_config.json"
    data_root_arg = ""
    if len(argv) >= 1:
        if argv[0].endswith(".json"):
            config = Path(argv[0])
        else:
            data_root_arg = argv[0]
            if len(argv) >= 2:
                config = Path(argv[1])
    if not config.is_file():
        sys.exit(f"[ERROR] 配置文件不存在: {config}")
    return config, data_root_arg


def load_cfg(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def abspath(p):
    if not p:
        return ""
    p = Path(p)
    return str(p if p.is_absolute() else ROOT / p)


def parse_batch_date(name):
    m = re.match(r"^(\d{6})_", name)
    if not m:
        return None
    s = m.group(1)
    return int(s[2:4]), int(s[4:6])


def parse_clip_dates(data_root):
    dates = []
    for name in os.listdir(data_root):
        path = os.path.join(data_root, name)
        if not os.path.isdir(path):
            continue
        for m in re.finditer(r"_(\d{4})_(\d{2})_(\d{2})_", name):
            dates.append((int(m.group(2)), int(m.group(3))))
    return dates


def extract_vpt_paths(vpt_script):
    """从 VPT 脚本模板读取 user_config_input/output_folder。"""
    with open(vpt_script, encoding="utf-8") as f:
        content = f.read()
    img_m = re.search(r'user_config_input_folder\s*=\s*"([^"]*)"', content)
    xml_m = re.search(r'user_config_output_folder\s*=\s*"([^"]*)"', content)
    if not img_m or not xml_m:
        return "", ""
    return img_m.group(1), xml_m.group(1)


def resolve_vpt_old_paths(vpt_script, vpt_old_img, vpt_old_xml):
    """配置留空时，从 VPT 脚本自动读取待替换的路径锚点。"""
    if vpt_old_img and vpt_old_xml:
        return vpt_old_img, vpt_old_xml, "pipeline_config.json"
    if not vpt_script or not os.path.isfile(vpt_script):
        return vpt_old_img, vpt_old_xml, ""
    auto_img, auto_xml = extract_vpt_paths(vpt_script)
    if auto_img and auto_xml:
        return auto_img, auto_xml, f"自动读取 {vpt_script}"
    return vpt_old_img, vpt_old_xml, ""


def resolve_info_json_override(tools):
    override = tools.get("info_json_override", "")
    if override:
        return abspath(override), "手动指定 info_json_override"
    return "", "按每个 clip 目录名的月日自动选择标定模板（>=12-10 使用 1210 模板）"


def detect_resources(opts):
    cpus = opts.get("cpus")
    if cpus is None:
        cpus = os.cpu_count() or 1
    cpus = max(1, int(cpus))

    gpus = opts.get("gpus", [0])
    if not isinstance(gpus, list):
        gpus = [gpus]
    gpus = [int(g) for g in gpus]

    workers = opts.get("workers")
    if workers is None:
        workers = cpus
    workers = max(1, min(int(workers), cpus))
    return cpus, gpus, workers


def format_output_name(template, batch_id):
    return str(template).replace("{batch_id}", batch_id)


def resolve_paths(cfg, config_path, data_root_arg):
    data_root = os.path.abspath((data_root_arg or cfg["data_root"]).rstrip("/\\"))
    if not os.path.isdir(data_root):
        sys.exit(f"[ERROR] data_root 不存在: {data_root}")

    batch_id = os.path.basename(data_root)

    # =========================
    # ✅ 修改1：从 config 读取输出路径
    # =========================
    output_cfg = cfg.get("output", {})
    output_root = output_cfg.get(
        "root",
        "/defaultShare/3D_Datasets/baidu_3D_new/new_data_json"
    )

    # =========================
    # ❗保持：不再生成 batch 子目录（按你当前需求）
    # =========================
    final_dir = output_root

    os.makedirs(final_dir, exist_ok=True)

    tools = cfg.get("tools", {})
    opts = cfg.get("options", {})

    cpus, gpus, workers = detect_resources(opts)
    info_json, calib_reason = resolve_info_json_override(tools)

    vpt_script = tools.get("vpt_script", "")
    vpt_old_img, vpt_old_xml, vpt_path_src = resolve_vpt_old_paths(
        vpt_script,
        tools.get("vpt_old_img_dir", ""),
        tools.get("vpt_old_xml_dir", ""),
    )

    motion_cfg = cfg.get("step2", {}).get("motion_comp", {})
    cam13_cfg = cfg.get("step6_cam13", {})

    work_dir = os.path.join("/tmp", batch_id)

    json_final = os.path.join(
        final_dir,
        format_output_name(
            output_cfg.get(
                "final_json",
                "new_baidu_train_new_class_{batch_id}_new_f2.json",
            ),
            batch_id,
        ),
    )
    json_final_l2 = os.path.join(
        final_dir,
        format_output_name(
            output_cfg.get(
                "final_json_l2",
                "new_baidu_train_new_class_{batch_id}_new_f2_l2.json",
            ),
            batch_id,
        ),
    )
    json_final_cam13 = os.path.join(
        final_dir,
        format_output_name(
            output_cfg.get(
                "final_json_cam13",
                "new_baidu_train_new_class_{batch_id}_new_f2_cam13.json",
            ),
            batch_id,
        ),
    )
    cam13_images_root = output_cfg.get(
        "cam13_images_root",
        "/defaultShare/3D_Datasets/baidu_3D_2M",
    )
    cam13_img_dir = os.path.join(
        cam13_images_root,
        format_output_name(
            output_cfg.get(
                "cam13_images_dir",
                "{batch_id}_2M",
            ),
            batch_id,
        ),
    )
    os.makedirs(cam13_img_dir, exist_ok=True)

    return {
        "py": cfg.get("python", "python"),
        "batch_id": batch_id,
        "data_root": data_root,
        "work_dir": work_dir,
        "dir_list": os.path.join(work_dir, "dir_list.txt"),
        "json_step2": os.path.join(work_dir, "step2.json"),
        "json_step2_l2": os.path.join(work_dir, "step2_l2.json"),
        "img_dir": os.path.join(work_dir, "images_flat"),
        "xml_dir": os.path.join(work_dir, "xml"),
        "json_final": json_final,
        "json_final_l2": json_final_l2,
        "json_final_cam13": json_final_cam13,
        "cam13_img_dir": cam13_img_dir,
        "info_json": info_json,
        "calib_reason": calib_reason,
        "cam_map": abspath(tools.get("cam_map_json", "")),
        "vpt_script": vpt_script,
        "vpt_old_img": vpt_old_img,
        "vpt_old_xml": vpt_old_xml,
        "vpt_path_src": vpt_path_src,
        "cpus": cpus,
        "gpus": gpus,
        "workers": workers,
        "iou_min": opts.get("iou_min", 0.30),
        "req_xml": opts.get("require_xml_match", True),
        "force_step4": opts.get("force_step4", False),
        "motion_comp_enabled": motion_cfg.get("enabled", True),
        "process_cam_dirs": motion_cfg.get("process_cam_dirs", ["cam12", "cam13"]),
        "async_cam_dirs": motion_cfg.get("async_cam_dirs", ["cam12", "cam13"]),
        "max_async_dt_s": motion_cfg.get("max_async_dt_s", 0.09),
        "dt_scale": motion_cfg.get("dt_scale", 1.0),
        "cam13_enabled": cam13_cfg.get("enabled", True),
        "cam13_keep_cam_keyword": cam13_cfg.get("keep_cam_keyword", "cam0"),
        "cam13_yaw_deg": cam13_cfg.get("yaw_deg", 0.0),
        "cam13_pitch_deg": cam13_cfg.get("pitch_deg", 5.0),
        "cam13_roll_deg": cam13_cfg.get("roll_deg", 0.0),
        "cam13_cx_offset": cam13_cfg.get("cx_offset", 0.0),
        "cam13_cy_offset": cam13_cfg.get("cy_offset", 0.0),
        "cam13_focal_scale": cam13_cfg.get("focal_scale", 1.0),
    }


def code_env():
    """code/ 下脚本需 import cr_baidu_json_12_13 等同级模块。"""
    env = os.environ.copy()
    code_path = str(CODE_DIR)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = code_path + (os.pathsep + existing if existing else "")
    return env


def run(cmd, **kwargs):
    print(">>>", " ".join(str(c) for c in cmd))
    if "env" not in kwargs and any(str(CODE_DIR) in str(c) for c in cmd):
        kwargs["env"] = code_env()
    subprocess.run(cmd, check=True, **kwargs)


def read_roots(dir_list):
    roots = []
    with open(dir_list, encoding="utf-8") as f:
        for line in f:
            p = line.strip().rstrip("\\").strip()
            if p:
                roots.append(p)
    if not roots:
        sys.exit("[ERROR] dir_list 为空，请检查 data_root 下是否有 clip 子目录")
    return roots


def count_files(d, exts):
    if not os.path.isdir(d):
        return 0
    return sum(
        1 for f in os.listdir(d)
        if os.path.isfile(os.path.join(d, f)) and f.lower().endswith(exts)
    )


def list_image_files(img_dir):
    if not os.path.isdir(img_dir):
        return []
    exts = (".jpg", ".jpeg", ".png", ".bmp")
    return sorted(
        f for f in os.listdir(img_dir)
        if os.path.isfile(os.path.join(img_dir, f)) and f.lower().endswith(exts)
    )


def xml_name_for_image(img_name):
    return os.path.splitext(img_name)[0] + ".xml"


def list_pending_vpt_images(img_dir, xml_dir):
    pending = []
    for img in list_image_files(img_dir):
        if not os.path.isfile(os.path.join(xml_dir, xml_name_for_image(img))):
            pending.append(img)
    return pending


def shard_list(items, n):
    if n <= 1:
        return [items]
    shards = [[] for _ in range(n)]
    for i, item in enumerate(items):
        shards[i % n].append(item)
    return shards


def clear_dir_entries(dir_path):
    if not os.path.isdir(dir_path):
        return
    for name in os.listdir(dir_path):
        path = os.path.join(dir_path, name)
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)


def populate_shard_dir(shard_dir, filenames, source_dir):
    os.makedirs(shard_dir, exist_ok=True)
    clear_dir_entries(shard_dir)
    for name in filenames:
        src = os.path.abspath(os.path.join(source_dir, name))
        dst = os.path.join(shard_dir, name)
        if not os.path.exists(dst):
            os.symlink(src, dst)


def replace_vpt_config_path(content, config_key, old_path, new_path):
    """仅替换 user_config_* 配置行，避免 input/output 前缀重叠导致的全局 replace 顺序 bug。"""
    if not old_path:
        return content
    pattern = rf'({re.escape(config_key)}\s*=\s*"){re.escape(old_path)}(")'
    new_content, n = re.subn(pattern, rf"\1{new_path}\2", content, count=1)
    if n != 1:
        sys.exit(
            f"[ERROR] VPT 脚本路径替换失败: {config_key}\n"
            f"        待替换: {old_path}\n"
            f"        请检查 vpt_script 模板或 tools.vpt_old_*_dir 配置"
        )
    return new_content


def write_vpt_script(vpt_script,
                     vpt_old_img,
                     vpt_old_xml,
                     shard_img,
                     shard_xml,
                     out_path):
    with open(vpt_script, encoding="utf-8") as f:
        content = f.read()

    content = replace_vpt_config_path(
        content, "user_config_output_folder", vpt_old_xml, shard_xml
    )
    content = replace_vpt_config_path(
        content, "user_config_input_folder", vpt_old_img, shard_img
    )

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    os.chmod(out_path, 0o755)


def vpt_xml_legacy_dirs(work_dir, gpu_ids):
    """旧版 write_vpt_script 误写到 *_img_xml_adas_det_* 或 images_flat_xml_adas_det_* 的目录。"""
    dirs = []
    for gpu_id in gpu_ids:
        pattern = os.path.join(work_dir, f"vpt_shard_{gpu_id}_img_xml_adas_det_*")
        dirs.extend(sorted(glob.glob(pattern)))
    dirs.extend(sorted(glob.glob(os.path.join(work_dir, "images_flat_xml_adas_det_*"))))
    return dirs


def merge_existing_vpt_xml(p, shard_xml_dirs=None):
    """从分片 xml 目录及旧版误写目录合并 XML 到 xml/。"""
    src_dirs = []
    seen = set()

    def add_dir(d):
        d = os.path.abspath(d)
        if d in seen or not os.path.isdir(d):
            return
        seen.add(d)
        src_dirs.append(d)

    for d in shard_xml_dirs or []:
        add_dir(d)
    for d in vpt_xml_legacy_dirs(p["work_dir"], p["gpus"]):
        add_dir(d)

    if not src_dirs:
        return 0
    merged = merge_xml_dirs(src_dirs, p["xml_dir"])
    if merged:
        print(f"[VPT] 合并 XML 到 {p['xml_dir']}，新增 {merged} 个")
    return merged


def merge_xml_dirs(src_dirs, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    merged = 0
    for src in src_dirs:
        if not os.path.isdir(src):
            continue
        for name in os.listdir(src):
            if not name.lower().endswith(".xml"):
                continue
            src_path = os.path.join(src, name)
            if not os.path.isfile(src_path):
                continue
            dst_path = os.path.join(dest_dir, name)
            if not os.path.isfile(dst_path):
                shutil.copy2(src_path, dst_path)
                merged += 1
    return merged

def run_vpt_parallel(p, pending_images):
    gpus = p["gpus"]
    shards = shard_list(pending_images, len(gpus))
    jobs = []

    for gpu_id, filenames in zip(gpus, shards):
        if not filenames:
            continue

        shard_img = os.path.join(
            p["work_dir"],
            f"vpt_shard_{gpu_id}_img"
        )

        shard_xml = os.path.join(
            p["work_dir"],
            f"vpt_shard_{gpu_id}_xml"
        )

        os.makedirs(shard_xml, exist_ok=True)

        populate_shard_dir(
            shard_img,
            filenames,
            p["img_dir"]
        )

        script_path = os.path.join(
            p["work_dir"],
            f"vpt_run_gpu{gpu_id}.sh"
        )

        write_vpt_script(
            p["vpt_script"],
            p["vpt_old_img"],
            p["vpt_old_xml"],
            shard_img,
            shard_xml,
            script_path,
        )

        jobs.append(
            (
                script_path,
                gpu_id,
                len(filenames),
                shard_xml,
            )
        )

    if not jobs:
        print("[AUTO] 无待处理图片，跳过 VPT")
        return

    print(
        f"[VPT] {len(jobs)} 路 GPU 并行，待处理 {len(pending_images)} 张"
    )

    for script_path, gpu_id, count, _ in jobs:
        print(f"  GPU {gpu_id}: {count} 张")

    def _run_one(job):
        script_path, gpu_id, _, _ = job
        env = os.environ.copy()
        env["CUDA_VISIBLE_DEVICES"] = str(gpu_id)

        print(f">>> CUDA_VISIBLE_DEVICES={gpu_id} bash {script_path}")
        print(
            f">>> bash {script_path} {gpu_id}"
        )

        subprocess.run(
            ["bash", script_path, str(gpu_id)],
            check=True,
        )

    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futures = [
            ex.submit(_run_one, job)
            for job in jobs
        ]

        for fut in as_completed(futures):
            fut.result()

    # 正常目录 + legacy目录 一起合并
    merged = merge_existing_vpt_xml(
        p,
        [job[3] for job in jobs]
    )

    print(
        f"[VPT] 合并 XML 到 {p['xml_dir']}，新增 {merged} 个"
    )


def run_step4(p):
    if not os.path.isfile(p["vpt_script"]):
        sys.exit(f"[ERROR] VPT 脚本不存在: {p['vpt_script']}")
    if not p["vpt_old_img"] or not p["vpt_old_xml"]:
        sys.exit(
            "[ERROR] 无法确定 VPT 路径锚点。请在 tools 填写 vpt_old_img_dir / vpt_old_xml_dir，\n"
            "        或确保 vpt_script 内含 user_config_input_folder / user_config_output_folder"
        )

    pending = list_pending_vpt_images(p["img_dir"], p["xml_dir"])
    if not pending:
        print("[AUTO] 所有图片已有 XML，跳过 VPT")
        return

    if len(p["gpus"]) > 1:
        run_vpt_parallel(p, pending)
        return

    script_path = os.path.join(p["work_dir"], "vpt_run.sh")
    write_vpt_script(
        p["vpt_script"], p["vpt_old_img"], p["vpt_old_xml"],
        p["img_dir"], p["xml_dir"], script_path,
    )
    run(["bash", script_path, str(p["gpus"][0])])

def cleanup_work_dir(work_dir):
    """删除 /tmp/{batch} 中间工作目录。"""
    if not os.path.isdir(work_dir):
        return
    try:
        shutil.rmtree(work_dir)
        print(f"[CLEAN] 删除工作目录: {work_dir}")
    except Exception as e:
        print(f"[WARN] 删除工作目录失败 {work_dir}: {e}")


def build_step5_cmd(py, in_json, xml_dir, out_json, iou_min, req_xml, workers=1):
    cmd = [
        py,
        str(ROOT / "step_5" / "data_update_class.py"),
        "--in_json", in_json,
        "--xml_dir", xml_dir,
        "--out_json", out_json,
        "--iou_min", str(iou_min),
        "--workers", str(workers),
    ]
    if req_xml:
        cmd.append("--require_xml_match_to_keep")
    return cmd


def run_step2_motion_comp(p, roots):
    if not p["motion_comp_enabled"]:
        print("[SKIP] Step2b 运动补偿已关闭 (step2.motion_comp.enabled=false)")
        return
    cmd = [
        p["py"],
        str(CODE_DIR / "build_motion_comp_json.py"),
        "--roots", *roots,
        "--out_json", p["json_step2_l2"],
        "--process_cam_dirs", *p["process_cam_dirs"],
        "--async_cam_dirs", *p["async_cam_dirs"],
        "--max_async_dt_s", str(p["max_async_dt_s"]),
        "--dt_scale", str(p["dt_scale"]),
        "--workers", str(p["workers"]),
    ]
    if p["info_json"]:
        cmd += ["--info_json", p["info_json"]]
    if p["cam_map"] and os.path.isfile(p["cam_map"]):
        cmd += ["--cam_map_json", p["cam_map"]]
    run(cmd, env=code_env())


def run_step5_branch(p, in_json, out_json, label):
    print(f"========== Step5 ({label}): XML 匹配更新类别 ==========")
    run(build_step5_cmd(
        p["py"], in_json, p["xml_dir"], out_json, p["iou_min"], p["req_xml"], p["workers"]
    ))


def run_step6_cam13(p):
    if not p["cam13_enabled"]:
        print("[SKIP] Step6 cam13 后处理已关闭 (step6_cam13.enabled=false)")
        return
    if not os.path.isfile(p["json_final"]):
        sys.exit(f"[ERROR] Step6 需要 Step5a 输出: {p['json_final']}")
    os.makedirs(p["cam13_img_dir"], exist_ok=True)
    cmd = [
        p["py"],
        str(CODE_DIR / "cr_cam13_img_json.py"),
        "--data_path", p["json_final"],
        "--output_images_dir", p["cam13_img_dir"],
        "--output_json_path", p["json_final_cam13"],
        "--keep_cam_keyword", p["cam13_keep_cam_keyword"],
        "--yaw_deg", str(p["cam13_yaw_deg"]),
        "--pitch_deg", str(p["cam13_pitch_deg"]),
        "--roll_deg", str(p["cam13_roll_deg"]),
        "--cx_offset", str(p["cam13_cx_offset"]),
        "--cy_offset", str(p["cam13_cy_offset"]),
        "--focal_scale", str(p["cam13_focal_scale"]),
        "--workers", str(p["workers"]),
    ]
    run(cmd, env=code_env())


def main():
    config_path, data_root_arg = parse_args(sys.argv[1:])
    cfg = load_cfg(config_path)
    p = resolve_paths(cfg, config_path, data_root_arg)
    py = p["py"]

    os.makedirs(p["work_dir"], exist_ok=True)
    os.makedirs(p["img_dir"], exist_ok=True)
    os.makedirs(p["xml_dir"], exist_ok=True)

    print(f"批次      : {p['batch_id']}")
    print(f"输入数据  : {p['data_root']}")
    print(f"输出目录  : {p['work_dir']}")
    print(f"标定模板  : {p['info_json'] or 'auto-per-clip'}")
    print(f"          ({p['calib_reason']})")
    print(f"并行资源  : CPU={p['cpus']} workers={p['workers']} GPUs={p['gpus']}")
    if p["vpt_path_src"]:
        print(f"VPT 路径  : ({p['vpt_path_src']})")
    print(f"JSON (未补偿): {p['json_final']}")
    if p["motion_comp_enabled"]:
        print(f"JSON (运动补偿 l2): {p['json_final_l2']}")
    if p["cam13_enabled"]:
        print(f"JSON (cam13): {p['json_final_cam13']}")
        print(f"cam13 图像  : {p['cam13_img_dir']}")
    print()

    print("========== Step 1: 扫描 clip 目录 ==========")
    run([py, str(ROOT / "step_1" / "get_pth_txt.py"),
         "--root", p["data_root"], "--out", p["dir_list"], "--sort"])

    roots = read_roots(p["dir_list"])

    print("========== Step 2a: 3D→2D 生成 JSON（未补偿，全相机）==========")
    cmd2 = [py, str(ROOT / "step_2" / "cr_baidu_json.py"),
            "--roots", *roots,
            "--out_json", p["json_step2"],
            "--workers", str(p["workers"])]
    if p["info_json"]:
        cmd2 += ["--info_json", p["info_json"]]
    if p["cam_map"] and os.path.isfile(p["cam_map"]):
        cmd2 += ["--cam_map_json", p["cam_map"]]
    run(cmd2)

    print("========== Step 2b: cam12/13 时间运动补偿 JSON ==========")
    run_step2_motion_comp(p, roots)

    print("========== Step 3: 拷贝并重命名图片（基于 step2.json）==========")
    run([py, str(ROOT / "step_3" / "cp_img.py"),
         "--json", p["json_step2"], "--out_dir", p["img_dir"],
         "--workers", str(p["workers"])])

    print("========== Step 4: VPT 预标注生成 XML（共用）==========")
    run_vpt = True
    if not p["force_step4"]:
        imgs = count_files(p["img_dir"], (".jpg", ".jpeg", ".png"))
        xmls = count_files(p["xml_dir"], (".xml",))
        if imgs > 0 and xmls >= imgs:
            print(f"[AUTO] XML 已齐全 ({xmls}/{imgs})，跳过 VPT")
            run_vpt = False

    if run_vpt:
        run_step4(p)

    run_step5_branch(p, p["json_step2"], p["json_final"], "未补偿")

    if p["motion_comp_enabled"]:
        if not os.path.isfile(p["json_step2_l2"]):
            sys.exit(f"[ERROR] 运动补偿 JSON 不存在: {p['json_step2_l2']}")
        run_step5_branch(p, p["json_step2_l2"], p["json_final_l2"], "运动补偿 l2")

    print("========== Step 6: cam0→cam13 几何 remap（基于未补偿最终 JSON）==========")
    run_step6_cam13(p)

    print()
    print("========== 完成 ==========")
    print(f"未补偿 JSON     : {p['json_final']}")
    if p["motion_comp_enabled"]:
        print(f"运动补偿 JSON   : {p['json_final_l2']}")
    if p["cam13_enabled"]:
        print(f"cam13 JSON      : {p['json_final_cam13']}")

    cleanup_work_dir(p["work_dir"])
    print("[CLEAN] 中间工作目录清理完成")

if __name__ == "__main__":
    main()
