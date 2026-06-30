#!/usr/bin/env bash
# Step4 包装脚本：根据 config 调用外部 VPT 预标注，或校验 XML 是否已就绪
set -euo pipefail

CONFIG="${1:?用法: bash step_4/run_vpt_wrapper.sh <config.conf>}"
# shellcheck disable=SC1090
source "$CONFIG"

: "${IMAGES_FLAT_DIR:?IMAGES_FLAT_DIR 未设置}"
: "${XML_DIR:?XML_DIR 未设置}"
: "${LOG_DIR:=${WORK_DIR}/logs}"

mkdir -p "$LOG_DIR" "$XML_DIR"

log() { echo "[$(date '+%F %T')] [step4] $*"; }

count_files() {
  local dir="$1" ext="$2"
  if [[ ! -d "$dir" ]]; then
    echo 0
    return
  fi
  find "$dir" -maxdepth 1 -type f -name "*.${ext}" 2>/dev/null | wc -l | tr -d ' '
}

run_vpt_cmd() {
  log "执行 VPT_CMD: $VPT_CMD"
  # shellcheck disable=SC2086
  eval $VPT_CMD
}

run_vpt_sed() {
  : "${VPT_SCRIPT:?VPT_SCRIPT 未设置}"
  if [[ ! -f "$VPT_SCRIPT" ]]; then
    echo "[ERROR] VPT 脚本不存在: $VPT_SCRIPT" >&2
    exit 1
  fi
  if [[ -z "${VPT_OLD_IMG_DIR}" || -z "${VPT_OLD_XML_DIR}" ]]; then
    echo "[ERROR] 使用 VPT_SCRIPT 模式时，请在 config 中填写 VPT_OLD_IMG_DIR 与 VPT_OLD_XML_DIR" >&2
    echo "        （打开 VPT 脚本，复制其中当前的图片/XML 路径）" >&2
    exit 1
  fi

  local tmp_script="${LOG_DIR}/vpt_${BATCH_ID}_$(date +%Y%m%d_%H%M%S).sh"
  sed \
    -e "s|${VPT_OLD_IMG_DIR}|${IMAGES_FLAT_DIR}|g" \
    -e "s|${VPT_OLD_XML_DIR}|${XML_DIR}|g" \
    "$VPT_SCRIPT" > "$tmp_script"
  chmod +x "$tmp_script"
  log "已生成临时 VPT 脚本: $tmp_script"
  log "图片目录 -> ${IMAGES_FLAT_DIR}"
  log "XML 目录 -> ${XML_DIR}"
  bash "$tmp_script"
}

main() {
  local img_cnt xml_cnt ratio min_ratio

  img_cnt=$(count_files "$IMAGES_FLAT_DIR" "jpg")
  img_cnt=$(( img_cnt + $(count_files "$IMAGES_FLAT_DIR" "jpeg") ))
  img_cnt=$(( img_cnt + $(count_files "$IMAGES_FLAT_DIR" "png") ))

  log "图片目录: ${IMAGES_FLAT_DIR} (约 ${img_cnt} 张)"

  if [[ "${SKIP_STEP4}" == "true" ]]; then
    log "SKIP_STEP4=true，跳过 VPT 执行，仅校验 XML"
  elif [[ -n "${VPT_CMD// /}" ]]; then
    run_vpt_cmd
  elif [[ -n "${VPT_SCRIPT}" ]]; then
    run_vpt_sed
  else
    echo "[ERROR] 请在 config 中设置 VPT_CMD 或 VPT_SCRIPT" >&2
    exit 1
  fi

  xml_cnt=$(count_files "$XML_DIR" "xml")
  log "XML 目录: ${XML_DIR} (${xml_cnt} 个)"

  if [[ "$img_cnt" -gt 0 && "$xml_cnt" -eq 0 ]]; then
    echo "[ERROR] 有图片但无 XML，Step4 可能失败" >&2
    exit 1
  fi

  min_ratio="${STEP4_XML_MIN_RATIO:-0}"
  if [[ "$img_cnt" -gt 0 ]] && awk -v m="$min_ratio" 'BEGIN { exit (m > 0) ? 0 : 1 }'; then
    ratio=$(awk -v x="$xml_cnt" -v i="$img_cnt" 'BEGIN {printf "%.4f", x / i}')
    log "XML/图片 比例: ${ratio} (要求 >= ${min_ratio})"
    awk -v r="$ratio" -v m="$min_ratio" 'BEGIN { exit (r >= m) ? 0 : 1 }' || {
      echo "[ERROR] XML 数量不足，请检查 VPT 预标注" >&2
      exit 1
    }
  fi

  log "Step4 完成"
}

main "$@"
