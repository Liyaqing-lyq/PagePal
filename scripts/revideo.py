"""只重跑图生视频、其它阶段全部复用：把降级成 Ken Burns 的页面换成真实动效。

为什么需要它：冷链路里图像、配音、理解都成功了，只有 i2v 因为余额/排队失败而降级。
整本重造要重付图像与理解的费用，也很慢；这个脚本只对 keyframes/ 里的关键帧重新提交
图生视频，然后重合成、重算时间戳，几分钟就能把一本书"救"回来。

用法：
    python scripts/revideo.py                 # 书架里所有含降级页的书
    python scripts/revideo.py test_hedgehog   # 只处理一本
    python scripts/revideo.py test_hedgehog --force   # 已经是真视频的页也重做
"""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agents.generation import videogen, compose      # noqa: E402
from backend.services.media import ffmpeg_exe               # noqa: E402

# 真 i2v 回来的是硅基流动的 960x960 / 16fps / bt709 短片；
# Ken Burns 兜底是本地 ffmpeg 出的 1280x720(或960) / 25fps，靠分辨率+帧率区分最稳。
def _video_line(path: Path) -> str:
    try:
        out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)],
                             capture_output=True, text=True, timeout=60).stderr
        for line in out.splitlines():
            if "Video:" in line:
                return line
    except Exception:
        pass
    return ""


def is_real(path: Path) -> bool:
    """真 i2v = 模型自己定的分辨率（Wan 960x960/16fps、MiniMax 1440x736 等）；
    本地兜底（Ken Burns / 静态帧）固定输出 1280x720 / 25fps，靠分辨率区分最稳。"""
    if not path.exists():
        return False
    line = _video_line(path)
    if not line:
        return False
    if "1280x720" in line or "960x960" in line:
        return False
    return True


def wav_seconds(path: Path) -> float:
    import wave
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


def load_pages(bid: str):
    """从 structured/page_00N.json 还原每页的叙事事件，用作 i2v 提示词。"""
    pages = {}
    for f in sorted((ROOT / "output" / bid / "structured").glob("page_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        pages[d["page_no"]] = d
    return pages


def revideo(bid: str, force: bool = False, keep_new: bool = False) -> str:
    out = ROOT / "output" / bid
    kf_dir, clip_dir, audio_dir = out / "keyframes", out / "clips", out / "audio"
    if not kf_dir.exists():
        return "无 keyframes，跳过（老书需整本重造）"

    meta = load_pages(bid)
    items, skipped = [], 0
    # 关键帧有两种命名：重绘版 p001_a0.png、原画直通版 p001_orig.png
    seen = set()
    for kf in sorted(list(kf_dir.glob("p*_a0.png")) + list(kf_dir.glob("p*_orig.png"))):
        try:
            pno = int(kf.stem[1:4])
        except ValueError:
            continue
        if pno in seen:
            continue
        seen.add(pno)
        clip = clip_dir / f"p{pno:03d}.mp4"
        if not force and is_real(clip):
            skipped += 1
            continue
        page = meta.get(pno, {})
        shot = {
            "event": page.get("narrative_event") or page.get("vlm_description") or "",
            "camera": "推",
            "duration_s": wav_seconds(audio_dir / f"p{pno:03d}.wav") or 6.0,
        }
        items.append((SimpleNamespace(page_no=pno), shot, kf, clip))

    if not items:
        return f"全部已是真视频（跳过 {skipped} 页）"

    # 备份原片段，真视频没拿到就还原，避免"越修越差"
    bak = clip_dir / ".prev"
    bak.mkdir(exist_ok=True)
    for _, _, _, clip in items:
        if clip.exists():
            shutil.copy2(clip, bak / clip.name)

    t0 = time.time()
    batch = [(p, s, k) for p, s, k, _ in items]
    print(f"[{bid}] 提交 {len(batch)} 页图生视频（跳过已是真视频的 {skipped} 页）…")
    videogen.generate_batch(batch, out, fallback="kenburns",
                            log=lambda m: print("   ", m))
    elapsed = time.time() - t0

    real, degraded = [], []
    for _, _, _, clip in items:
        if is_real(clip):
            real.append(clip.stem)
        else:
            # 画面被重绘过的时候不能还原旧片段：旧片段还是"带假字/带黑带"的那版，
            # 宁可要新的推拉动画，也不要回去用坏画面。
            old = bak / clip.name
            if old.exists() and not keep_new:
                shutil.copy2(old, clip)
            degraded.append(clip.stem)

    # 重合成 + 重算时间戳（画面时长可能从 6s 变 5s）
    shots = []
    for clip in sorted(clip_dir.glob("p*.mp4")):
        pno = int(clip.stem[1:])
        wav = audio_dir / f"p{pno:03d}.wav"
        if wav.exists():
            shots.append((SimpleNamespace(page_no=pno), {"duration_s": 6}, clip, wav))
    final = compose.merge(shots, out, fade=True, transition="xfade") if shots else None

    try:
        from scripts.reindex_timestamps import fix_book
        print("   ", fix_book(bid))
    except Exception as e:
        print(f"   时间戳重算跳过: {e}")

    return (f"真视频 {len(real)} 页 {real}，降级 {len(degraded)} 页 {degraded}，"
            f"耗时 {elapsed/60:.1f} 分钟，成片 {final.name if final else '失败'}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv
    keep_new = "--keep-new" in sys.argv
    shelf = json.loads((ROOT / "data" / "bookshelf.json").read_text(encoding="utf-8"))
    ids = [b["book_id"] for b in shelf.get("books", [])]
    if args:
        ids = args
    for bid in ids:
        print(f"\n=== {bid} ===")
        print(revideo(bid, force=force, keep_new=keep_new))


if __name__ == "__main__":
    main()
