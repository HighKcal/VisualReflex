"""Local 1080p processing check. No downloads, training, annotations or Qt windows.

./scripts/python scripts/check_full_hd.py
Uses the existing system GStreamer reference script in a separate process.
"""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from random import Random
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns, process_time_ns
from zipfile import ZIP_DEFLATED, ZipFile
from zlib import crc32

import av
import cv2
import numpy as np

from check import APP, ROOT, git, snapshot
from visualreflex.edit import Recipe
from visualreflex.effects import Look
from visualreflex.media import Cancelled, Reader, file_hash
from visualreflex.project import Project
from visualreflex.render import render, reproduce

SOURCE = ROOT / "data/real/Bobcat_(Lynx_rufus).webm"
DIGEST = "9ba87be0eed5ac0b97cb31a222734919526e2ea4c78669939f57000490718390"
OUTPUT = ROOT / "artifacts/qa/full-hd"
REFERENCE = APP / "scripts/reference_decode.py"
SEED = 20261226
WIDTH, HEIGHT, COUNT = 1920, 1080, 520
START, STOP = 240, 270
NS = 1_000_000_000


def check(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, data):
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write("\n")


def sources():
    # Pin the processing path, including the deferred label hook on publication.
    files = ["pyproject.toml", "uv.lock", "scripts/check.py", "scripts/check_full_hd.py",
             "scripts/reference_decode.py"]
    files += [p.relative_to(APP).as_posix() for p in sorted((APP / "src/visualreflex").glob("*.py"))]
    return {f: (APP / f).read_bytes() for f in files}


def hardware():
    model = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                 if line.startswith("model name"))
    return dict(cpu=model, affinity=sorted(os.sched_getaffinity(0)),
                os=platform.freedesktop_os_release()["PRETTY_NAME"], kernel=platform.release(),
                python=platform.python_version(), av=av.__version__,
                ffmpeg=av.library_versions, opencv=cv2.__version__, cv_threads=cv2.getNumThreads(),
                cv_optimized=cv2.useOptimized(), numpy=np.__version__)


def memory():
    # Restrict peak to the running program, independent of the launcher's history.
    values = {s.split()[0]: int(s.split()[1]) for s in Path("/proc/self/status").read_text().splitlines()
              if s.startswith(("VmRSS:", "VmHWM:"))}
    return dict(rss_kib=values["VmRSS:"], peak_kib=values["VmHWM:"])


@contextmanager
def measure(log, name):
    before, cpu = perf_counter_ns(), process_time_ns()
    try:
        yield
    finally:
        elapsed = perf_counter_ns() - before
        log[name] = dict(wall_ns=elapsed, cpu_ns=process_time_ns() - cpu, **memory())
        print(f"{name}  {elapsed / NS:.3f} s", flush=True)


def distribution(ns):
    ms = np.asarray(ns, dtype=np.float64) / 1e6
    return dict(count=len(ms), min_ms=float(ms.min()), p50_ms=float(np.percentile(ms, 50)),
                p95_ms=float(np.percentile(ms, 95)), max_ms=float(ms.max()), total_ms=float(ms.sum()))


def reads(path, index, order, repeat=False):
    samples = []
    with Reader(path, index) as reader:
        for i in order:
            start = perf_counter_ns()
            rgb = reader.frame(i)
            elapsed = perf_counter_ns() - start
            row = dict(ordinal=i, ns=elapsed)
            if repeat:
                start = perf_counter_ns()
                cached = reader.frame(i)
                row["repeat_ns"] = perf_counter_ns() - start
                check(cached is rgb, f"재조회 캐시 불일치 {i}")
                del cached
            # These two external checks are deliberately outside the call timer.
            check(crc32(rgb) == index.signatures[i], f"원본 RGB 검사값 불일치 {i}")
            row["rgb_sha256"] = sha256(rgb).hexdigest()
            samples.append(row)
            del rgb
    return samples


def audio():
    with av.open(str(SOURCE)) as handle:
        track, = handle.streams.audio
        count, peak = 0, 0.
        for block in handle.decode(track):
            count += 1
            peak = max(peak, float(np.max(np.abs(block.to_ndarray()))))
        return dict(codec=track.cctx.name, blocks=count, max_abs=peak)


def cancel(p, asset, index, recipe):
    existing = p.assets(archived=True)
    files = set((p.root / "media").iterdir())
    signal = Event()
    with Reader(p.path(asset), index, interrupted=signal.is_set) as reader:
        reader.frame(0)
        signal.set()
        try:
            reader.frame(20)
        except Cancelled:
            signal.clear()
        else:
            raise ValueError("탐색 중단 요청이 반영되지 않았습니다.")
        check(crc32(reader.frame(20)) == index.signatures[20], "중단 뒤 탐색 복구 실패")

    def abort(phase, i, total):
        if phase == "파생 영상 생성" and i == 3:
            raise Cancelled()

    try:
        render(p, asset, "취소 확인", recipe, abort)
    except Cancelled:
        check(p.assets(archived=True) == existing and not any((p.root / ".work").iterdir())
              and set((p.root / "media").iterdir()) == files, "취소 후 작업물이 남았습니다.")
    else:
        raise ValueError("생성 중단 요청이 반영되지 않았습니다.")


def check_edit(p, source, clip, again):
    # Compute the oracle directly from source PTS and raw RGB, without calling
    # the schedule, the filter, or their inverse mappings to predict the result.
    parent, child, repeated = [p.index(k) for k in (source, clip, again)]
    original = parent.timeline
    expected_map = [[i, None] for i in range(START, STOP, 2)]
    check(p.mapping(clip) == p.mapping(again) == expected_map, "표본 대응 불일치")
    check(child.records() == repeated.records() and child.timeline.base == repeated.timeline.base,
          "재현한 시각·화소 지문 불일치")
    check(len(child.timeline) == len(expected_map) and child.meta["audio_streams"] == 0,
          "편집 장수 또는 오디오 불일치")
    rows = []
    with (Reader(p.path(source), parent) as a, Reader(p.path(clip), child) as b,
          Reader(p.path(again), repeated) as c):
        for i, (n, _) in enumerate(expected_map):
            stamp = child.timeline.stamps[i]
            factor = original.base * Fraction(2, 3)
            expected_pts = (original.stamps[n].pts - original.stamps[START].pts) * factor
            expected_duration = (original.stamps[n + 2].pts - original.stamps[n].pts) * factor
            check(stamp.pts * child.timeline.base == expected_pts and
                  stamp.duration * child.timeline.base == expected_duration, f"편집 시각 불일치 {i}")
            expected = np.minimum(a.frame(n)[:, ::-1].astype(np.uint16) + 12, 255).astype(np.uint8)
            check(np.array_equal(expected, b.frame(i)) and np.array_equal(expected, c.frame(i)),
                  f"편집 또는 재현 화소 불일치 {i}")
            rows.append(dict(index=i, source=n, pts=stamp.pts, duration=stamp.duration,
                             rgb_sha256=sha256(expected).hexdigest()))
    return dict(codec="png", time_base=str(child.timeline.base), frames=rows,
                duration=str(child.timeline.end), bytes=p.asset(clip)["size"],
                sha256=p.asset(clip)["sha256"], reproduction_sha256=p.asset(again)["sha256"])


def reference(path, output, *, png=False):
    args = ["/usr/bin/python3", "-B", str(REFERENCE), "--audit", "--seek", "--output", str(output)]
    if png:
        args.append("--png-table")
    output.mkdir(exist_ok=True)
    with (output / f"{path.name}.log").open("x") as log:
        subprocess.run([*args, str(path)], stdout=log, stderr=subprocess.STDOUT, check=True)
    return json.loads((output / f"{path.name}.json").read_text())


def compare_mov(run, expected):
    rows = reference(run / "edit.mov", run / "reference", png=True)
    base = Fraction(expected["time_base"])
    for row, target in zip(rows, expected["frames"], strict=True):
        check((row["width"], row["height"]) == (WIDTH, HEIGHT) and
              row["sha256"] == target["rgb_sha256"] and row["index"] == target["index"] and
              Fraction(row["mov_pts"], row["mov_timescale"]) == target["pts"] * base and
              Fraction(row["mov_duration"], row["mov_timescale"]) == target["duration"] * base,
              f"GStreamer MOV 대조 실패 {row['index']}")
    return dict(frames=len(rows), timescale=rows[0]["mov_timescale"],
                ticks=sum(r["mov_duration"] for r in rows))


def compare_source(run, path, index, sequential):
    rows = reference(SOURCE, run / "reference")
    t = index.timeline
    for i, (row, stamp) in enumerate(zip(rows, t.stamps, strict=True)):
        check((row["index"], row["width"], row["height"]) == (i, WIDTH, HEIGHT)
              and row["ns"] == t.times[i] * NS and row["buffer_pts_ns"] == stamp.pts * t.base * NS,
              f"GStreamer 원본 시각 또는 크기 불일치 {i}")

    # Video converters may disagree in RGB. Stream a second GStreamer pass
    # locally and bind every byte array to the first pass before comparing.
    send_rgb = ("from reference_decode import read_rgb\nimport sys\n"
                "for _, _, _, rgb in read_rgb(sys.argv[1]): sys.stdout.buffer.write(rgb)")
    args = ["/usr/bin/python3", "-B", "-c", send_rgb, str(SOURCE)]
    hist = np.zeros(256, dtype=np.int64)
    means = []
    with (subprocess.Popen(args, cwd=REFERENCE.parent, stdout=subprocess.PIPE) as proc,
          Reader(path, index) as reader):
        for i, row in enumerate(rows):
            raw = proc.stdout.read(WIDTH * HEIGHT * 3)
            check(sha256(raw).hexdigest() == row["sha256"], f"GStreamer RGB 재확인 실패 {i}")
            rgb = reader.frame(i)
            delta = cv2.absdiff(rgb, np.frombuffer(raw, np.uint8).reshape(rgb.shape))
            counts = cv2.calcHist([delta.ravel()], [0], None, [256], [0, 256]).ravel().astype(np.int64)
            means.append(float(counts @ np.arange(256) / delta.size))
            hist += counts
        check(proc.stdout.read(1) == b"" and proc.wait() == 0, "GStreamer RGB 장수 불일치")
    total = COUNT * WIDTH * HEIGHT * 3
    check(hist.sum() == total, "RGB 대조 표본 수 불일치")
    return dict(pts_matches=len(rows), durations_ns=dict(Counter(r["reported_duration_ns"] for r in rows)),
                duration_matches=sum(r["reported_duration_ns"] == s.duration * t.base * NS
                                     for r, s in zip(rows, t.stamps, strict=True)),
                identical_rgb_frames=sum(r["sha256"] == s["rgb_sha256"]
                                         for r, s in zip(rows, sequential, strict=True)),
                channel_values=total, mean_absolute_error=float(hist @ np.arange(256) / total),
                p95=int(np.searchsorted(hist.cumsum(), .95 * total)), maximum=int(np.flatnonzero(hist)[-1]),
                worst_frame=int(np.argmax(means)), worst_frame_mean=max(means), histogram=hist.tolist())


def run_checks(run, result):
    times = result["measurements"]
    result["input_before"] = file_hash(SOURCE)
    check(result["input_before"] == DIGEST, "지정된 보브캣 원본의 SHA-256과 다릅니다.")
    result["input_bytes"] = SOURCE.stat().st_size
    with TemporaryDirectory(dir=run) as workspace:
        p = Project.create(Path(workspace) / "처리 검사")
        with measure(times, "first_import"):
            asset = p.import_video(SOURCE)
        check(p.asset(asset)["sha256"] == DIGEST, "관리 사본 지문 불일치")
        p.update(asset, origin="recording", rights="local")
        for i in (1, 2):
            with measure(times, f"reimport_{i}"):
                check(p.import_video(SOURCE) == asset, "재등록 식별자 불일치")
        with measure(times, "reopen_and_load_index"):
            p = Project(p.root)
            index = p.index(asset)
        t, meta = index.timeline, index.meta
        check((meta["width"], meta["height"], meta["codec"], len(t)) == (WIDTH, HEIGHT, "vp8", COUNT)
              and not t.issues and not t.estimated_tail, "원본 크기·코덱·장수·표시 시각을 확인하세요.")
        steps = Counter(b.pts - a.pts for a, b in zip(t.stamps, t.stamps[1:]))
        result["video"] = dict(meta=meta, frames=len(t), start=str(t.origin), length=str(t.end), pts_steps=dict(steps),
                               durations=dict(Counter(s.duration for s in t.stamps)))
        save(run / "source-index.json", index.records())
        path = p.path(asset)
        rng = Random(SEED)
        anchors = [0, COUNT // 2, COUNT - 1]
        order = anchors + rng.sample([i for i in range(COUNT) if i not in anchors], 45)
        traces, stats = {}, {}
        for name, targets in (("sequential_1", range(COUNT)), ("sequential_2", range(COUNT)),
                              ("seek", order), ("sparse", range(0, COUNT, 30))):
            with measure(times, name):
                data = reads(path, index, targets, repeat=name == "seek")
            traces[name] = data
            stats[name] = distribution([r["ns"] for r in data])
            stats[name]["first_ns"] = data[0]["ns"]
            check(all(r["rgb_sha256"] == traces["sequential_1"][r["ordinal"]]["rgb_sha256"] for r in data),
                  f"반복·탐색 RGB 불일치 {name}")
        stats["cached"] = distribution([r["repeat_ns"] for r in traces["seek"]])
        result["reader"] = stats
        save(run / "reads.json", traces)
        recipe = Recipe(START, STOP, Look(mirror=True, brightness=12), speed="3/2", stride=2)
        result["recipe"] = recipe.to_dict()
        with measure(times, "render"):
            child = render(p, asset, "좌우 반전과 표시 시간 변경", recipe)
        mark = p.save_mark(asset, "비교 구간", START, STOP)
        state = [START + 10, START, STOP, mark]
        p.save_work(asset, "view", state)
        p = Project(p.root)
        check(p.work(asset, "view") == state and p.marks(asset)[0]["id"] == mark,
              "재열기 후 상태 복원 실패")
        with measure(times, "reproduce"):
            again = reproduce(p, child)
        result["app_peak_kib"] = memory()["peak_kib"]
        with measure(times, "verify_pixels_and_timing"):
            edit = check_edit(p, asset, child, again)
        save(run / "edit.json", edit)
        copyfile(p.path(child), run / "edit.mov")
        check(file_hash(run / "edit.mov") == edit["sha256"], "검사용 MOV 복사본 지문 불일치")
        result["edit"] = {k: v for k, v in edit.items() if k != "frames"}
        with measure(times, "cancellation"):
            cancel(p, asset, index, recipe)
        check(not p.rows("SELECT 1 FROM annotations LIMIT 1"), "예상하지 않은 주석이 있습니다.")
        result["checks"] = dict(reopened=True, cancelled_read_recovered=True,
                                cancelled_render_rolled_back=True, annotations=0)
        result["audio"] = audio()
        with measure(times, "reference_movie"):
            result["reference_movie"] = compare_mov(run, edit)
        with measure(times, "reference_source"):
            result["reference_source"] = compare_source(run, path, index, traces["sequential_1"])
        result["input_after"] = file_hash(SOURCE)
        check(result["input_after"] == DIGEST, "검사 도중 원본이 변경되었습니다.")


def main():
    run = OUTPUT / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run.mkdir(parents=True)
    print(run.relative_to(ROOT), flush=True)
    files = sources()
    with ZipFile(run / "source.zip", "x", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    result = dict(run=run.name, source=SOURCE.name, sha256=DIGEST, seed=SEED, hardware=hardware(),
                  command="./scripts/python scripts/check_full_hd.py",
                  source_sha256=snapshot(files), commit=git("rev-parse", "HEAD"),
                  git=git("--no-optional-locks", "status", "--short", "--branch", "-uall"),
                  initial=memory(), load_initial=os.getloadavg(), measurements={}, passed=False)
    try:
        run_checks(run, result)
        result["source_changed"] = snapshot(sources()) != result["source_sha256"]
        check(not result["source_changed"], "검사 중 처리 코드가 변경되었습니다. 다시 실행하세요.")
        result["passed"] = True
    except BaseException as exc:
        result["error"] = repr(exc)
        raise
    finally:
        result.update(final=memory(), load_final=os.getloadavg())
        save(run / "run.json", result)
    print("처리 검사 완료", run.relative_to(ROOT))


if __name__ == "__main__":
    main()
