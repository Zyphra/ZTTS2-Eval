#!/usr/bin/env bash
# Generate ZONOS3-Small audio in-process (scripts/gen/generate_zonos3_small.py on zonos3.Engine, q8 experts, one
# GPU; no server). Audio-only clone: the prompt wav's codec frames are the raw reference prefix, no transcript;
# engine audio sampling defaults, seed 0, zyphra-textnorm wherever it has the language. One engine load per
# language; writes <out_root>/<task>/<lang>/wavs/.
#
#   bash scripts/gen/run_zonos3_small.sh --task clean_mini --test-set "en zh" --limit 4
#   bash scripts/gen/run_zonos3_small.sh --task in-the-wild --gpu 2
#   GEN_DRIVER=scripts/gen/run_zonos3_small.sh GEN_MODEL=zonos3-small_reference \
#       sbatch --parsable --chdir="$(pwd -P)" --export=ALL --array=0-3 slurm/gen_job.sh
#
# Environment:
#   ZONOS3_SMALL_HOME      directory holding the `zonos3` package: a ZONOS3-Small checkout or a source snapshot.
#                          It goes first on PYTHONPATH; its SOURCE.txt, else its git rev, is recorded in
#                          gen_meta.json                                                          (required)
#   ZONOS3_SMALL_PY        python with ZONOS3-Small's dependencies (default $ZONOS3_SMALL_HOME/.venv/bin/python)
#   ZONOS3_SMALL_ARTIFACT  converted artifact directory (python -m zonos3.convert)               (required)
#
# Options (Kaldi-style "--name value", parsed by utils/parse_options.sh):
#   --model        system name                (default zonos3-small_reference)
#   --task         task group                 (default clean)
#   --test-set     languages within --task    (default: every language of the task)
#   --list-langs   true = print the languages that would run and exit (default false)
#   --out-root     results root (default: gen_default_out_root; zonos3_small row: results/<model>)
#   --gpu          GPU index                  (default ${CUDA_VISIBLE_DEVICES:-0})
#   --seed         sampling seed              (default 0)
#   --max-tokens   generated frames cap       (default 1350)
#   --max-streams  concurrent engine streams  (default 48)
#   --limit        only the first N utterances per set (default 0 = all)
#   --overwrite    regenerate existing wavs   (default false)
set -e

. scripts/gen/lib_gen.sh || { echo "error: run this from the repo root" 1>&2; exit 1; }

model=zonos3-small_reference
task=clean
test_set=
out_root=
list_langs=false
gpu=${CUDA_VISIBLE_DEVICES:-0}
seed=0
max_tokens=1350
max_streams=48
limit=0
overwrite=false

help_message="usage: bash scripts/gen/run_zonos3_small.sh [--model M] [--task T] [--test-set \"...\"] [--list-langs true] [--out-root D] [--gpu N] [--seed N] [--max-tokens N] [--max-streams N] [--limit N] [--overwrite true]"
. utils/parse_options.sh || exit 1

GEN_NAME="${model}"
names=$(gen_langs "${task}" "${test_set}") || exit 1
gen_maybe_list "${list_langs}" "${names}"
gen_nothing_to_do "${names}"

case "${overwrite}" in
    true|false) ;;
    *) echo "error: --overwrite must be true or false (got '${overwrite}')" 1>&2; exit 2 ;;
esac
[ -d "${ZONOS3_SMALL_HOME:-}/zonos3" ] || { echo "error: ZONOS3_SMALL_HOME has no zonos3/ package ('${ZONOS3_SMALL_HOME:-}')" 1>&2; exit 1; }
[ -n "${ZONOS3_SMALL_ARTIFACT:-}" ] || { echo "error: ZONOS3_SMALL_ARTIFACT is not set" 1>&2; exit 1; }
py="${ZONOS3_SMALL_PY:-${ZONOS3_SMALL_HOME}/.venv/bin/python}"
[ -x "${py}" ] || { echo "error: no runtime python '${py}' (set ZONOS3_SMALL_PY)" 1>&2; exit 1; }
[ -n "${out_root}" ] || out_root=$(gen_default_out_root zonos3_small "${model}")

if [ -f "${ZONOS3_SMALL_HOME}/SOURCE.txt" ]; then
    ZONOS3_SMALL_RUNTIME_REV=$(head -n 1 "${ZONOS3_SMALL_HOME}/SOURCE.txt")
else
    ZONOS3_SMALL_RUNTIME_REV=$(git -C "${ZONOS3_SMALL_HOME}" describe --always --dirty --abbrev=7 2>/dev/null || true)
fi
[ -n "${ZONOS3_SMALL_RUNTIME_REV}" ] || echo "[warn] no SOURCE.txt or git rev for ${ZONOS3_SMALL_HOME} (gen_meta.json runtime_rev = null)" 1>&2
export ZONOS3_SMALL_RUNTIME_REV CUDA_VISIBLE_DEVICES="${gpu}"
export PYTHONPATH="${ZONOS3_SMALL_HOME}${PYTHONPATH:+:${PYTHONPATH}}"

ow_opt=""; [ "${overwrite}" = "true" ] && ow_opt="--overwrite"

ran=0
for nm in ${names}; do
    data_dir="data/${task}/${nm}"
    out_dir="${out_root}/${task}/${nm}"
    if [ ! -f "${data_dir}/text" ]; then
        echo "[skip] ${data_dir}: no 'text' file" 1>&2
        continue
    fi
    echo "=== [${model}] ${data_dir} -> ${out_dir} (runtime ${ZONOS3_SMALL_RUNTIME_REV:-?}, gpu ${gpu}) ==="
    "${py}" scripts/gen/generate_zonos3_small.py \
        --artifact "${ZONOS3_SMALL_ARTIFACT}" \
        --data-dir "${data_dir}" \
        --out-dir "${out_dir}" \
        --seed "${seed}" \
        --max-tokens "${max_tokens}" \
        --max-streams "${max_streams}" \
        --limit "${limit}" \
        ${ow_opt}
    ran=$((ran + 1))
done

gen_require_ran "${ran}" "${names}" "${task}"

gen_done "${out_root}" "${task}" "${names}"
