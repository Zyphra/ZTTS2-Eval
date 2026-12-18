"""Generate ZONOS3-Small audio in-process (zonos3.Engine, q8 experts, one GPU) for a ZTTS2-Eval test set.

Runs in the ZONOS3-Small interpreter (scripts/gen/run_zonos3_small.sh puts the `zonos3` package of
ZONOS3_SMALL_HOME first on PYTHONPATH); from this repo it imports only utils.genclient (stdlib at import time).

For each utterance in <data-dir>/text the prompt wav is the voice, audio only (Engine.voice: its codec frames as a
raw reference prefix, no transcript), and the target text is spoken with the engine's audio sampling defaults
(T 0.75, top-k 80, top-p 0.69, repetition 2.4), seed --seed, at most --max-tokens frames (15 frames/s). Text
normalization (zyphra-textnorm, Engine.speak language=) is on exactly where the normalizer has the benchmark
language; every other language is sent as typed. Writes <out-dir>/wavs/<uid>.wav (44.1 kHz PCM16, atomic) and
gen_meta.json.

Usage (inside the runtime; see scripts/gen/run_zonos3_small.sh):
    python scripts/gen/generate_zonos3_small.py --artifact /path/to/artifact \\
        --data-dir data/clean/en --out-dir results/zonos3-small_reference/clean/en
"""
import argparse
import dataclasses
import os
import sys
import threading
import time
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, REPO)
from utils.genclient import (  # noqa: E402
    apply_limit, benchmark_lang, format_error, load_test_set, pending_uids, run_generate_loop,
    write_gen_meta_once)

#: No utterance finished for this long: an engine thread died (its streams then wait forever), so exit non-zero
#: and let the job rerun the leaf (finished wavs are kept).
STALL_SECONDS = 600


def main():
    ap = argparse.ArgumentParser(description="Generate TTS audio with the ZONOS3-Small engine.")
    ap.add_argument("--artifact", required=True, help="converted artifact directory (python -m zonos3.convert)")
    ap.add_argument("--data-dir", required=True,
                    help="test-set dir containing 'text' and 'prompt_wav.scp'; its basename is the "
                         "benchmark language")
    ap.add_argument("--out-dir", required=True, help="output dir; wavs are written to <out-dir>/wavs/")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=1350,
                    help="generated frames cap; 1350 = 90 s at 15 frames/s, >= 2x the longest target")
    ap.add_argument("--max-streams", type=int, default=48,
                    help="concurrent engine streams (the engine step is CPU-bound: 48 runs ~1.7x the "
                         "throughput of 16)")
    ap.add_argument("--limit", type=int, default=0, help="only the first N utterances")
    ap.add_argument("--overwrite", action="store_true",
                    help="regenerate even if the output wav already exists")
    args = ap.parse_args()

    lang = benchmark_lang(args.data_dir)
    texts, prompts, _, uids = load_test_set(args.data_dir, need_prompt_text=False)
    uids = apply_limit(uids, args.limit)
    wav_dir = os.path.join(args.out_dir, "wavs")
    os.makedirs(wav_dir, exist_ok=True)
    if not pending_uids(uids, wav_dir, args.overwrite):
        print(f"done: 0 ok, {len(uids)} skipped, 0 failed -> {wav_dir}")
        return

    import torch
    from zonos3 import Audio, Done, Engine, textnorm
    from zonos3.audio import read_wav, write_wav
    from zonos3.config import FRAME_RATE, SAMPLE_RATE

    try:
        code = textnorm.language_code(lang)
    except ValueError:
        code = None

    t0 = time.time()
    engine = Engine.load(args.artifact, devices=(0,), precision="q8", max_streams=args.max_streams,
                         max_queue=4 * args.max_streams)
    print(f"[zonos3-small] engine ready in {time.time() - t0:.0f}s ({args.artifact})", flush=True)

    # Kept from the FIRST run of a resumed dir unless --overwrite regenerates.
    write_gen_meta_once(
        args.out_dir,
        args.overwrite,
        model="zonos3-small",
        artifact=os.path.abspath(args.artifact),
        runtime_rev=os.environ.get("ZONOS3_SMALL_RUNTIME_REV"),
        precision="q8",
        max_streams=args.max_streams,
        speaker_mode="reference",
        reference="prompt wav audio only (Engine.voice), no transcript",
        language=code,
        text_normalization=code is not None,
        seed=args.seed,
        max_tokens=args.max_tokens,
        sampling=dataclasses.asdict(engine.audio_defaults),
    )

    sampling = {"seed": args.seed}
    max_seconds = args.max_tokens / FRAME_RATE
    lock = threading.Lock()
    state = {"last": time.time(), "at_max": 0}

    def generate(uid):
        out_path = os.path.join(wav_dir, uid + ".wav")
        try:
            wave, sr = read_wav(prompts[uid])
            stream = engine.speak(texts[uid], voices=[engine.voice(wave, sr)], sampling=sampling,
                                  max_seconds=max_seconds, language=code)
            chunks, done = [], None
            for ev in stream:
                if isinstance(ev, Audio):
                    chunks.append(ev.pcm)
                elif isinstance(ev, Done):
                    done = ev
            if not chunks:
                return uid, f"no audio (finish_reason {done and done.finish_reason})", 0.0
            pcm = torch.cat(chunks)
            tmp = out_path + ".tmp.wav"
            write_wav(tmp, pcm, SAMPLE_RATE)
            os.replace(tmp, out_path)  # atomic: never leave a half-written .wav
            with lock:
                state["at_max"] += done.finish_reason == "length"
            return uid, "ok", pcm.numel() / SAMPLE_RATE
        except Exception as e:  # noqa: BLE001 - logged per uid; the job's coverage check gates the leaf
            return uid, format_error(e), 0.0
        finally:
            with lock:
                state["last"] = time.time()

    def watchdog():
        while True:
            time.sleep(30)
            with lock:
                idle = time.time() - state["last"]
            if idle > STALL_SECONDS:
                print(f"[zonos3-small] STALLED: no utterance finished in {idle:.0f}s; exiting", flush=True)
                os._exit(3)

    threading.Thread(target=watchdog, daemon=True).start()
    # Twice the streams keeps the engine's queue fed while finished streams write their wavs.
    run_generate_loop(uids, generate, 2 * args.max_streams, desc="generate", wav_dir=wav_dir,
                      overwrite=args.overwrite)
    print(f"[zonos3-small] {state['at_max']} utterance(s) stopped at --max-tokens")
    engine.close()


if __name__ == "__main__":
    main()
