"""Full, untrimmed display sequences with separate post-hoc evidence."""
from __future__ import annotations

from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
import stat
import zlib

import numpy as np

from .audit import require
from .dataset import Policy, digest, stream_inputs
from .media import Index, Reader, check_files, file_hash, quiet, stat_identity
from .project import Project, check_origin, dumps, new_folder
from .releases import review_export, snapshot
from .stream_reader import FORMAT, INPUT, MAX_MANIFEST, SPLITS, read_rgb
from .study import View


PRIVATE = ("source.json", "timeline.jsonl", "truth.json")


def _line(value):
    return (dumps(value) + "\n").encode("utf-8")


def _times(samples, base):
    """No look-ahead, including when the very first timestamp is missing."""
    origin = samples[0][0]
    anchor = None
    for ordinal, sample in enumerate(samples):
        pts = sample[0]
        elapsed = None
        if pts is None:
            status = "missing"
        elif anchor is not None and pts <= anchor:
            status = "duplicate" if pts == anchor else "regression"
        else:
            anchor = pts
            status = "no_origin" if origin is None else "observed"
            if origin is not None:
                elapsed = str((pts - origin) * base)
        yield dict(ordinal=ordinal, elapsed_pts_s=elapsed, pts_status=status)


def _guard(project, value):
    _, problems = review_export(project, value)
    require(not problems, "\n".join(problems))


def _sources(project, value, assets, progress, stamps):
    selected = set(value["stream_inputs"])
    refs = {r["annotation"]: r["data"]["reference"] for r in value["tables"]["revisions"]}
    selected.update(refs[k] for k in value["included"] if refs[k])
    selected.update({row["data"]["evidence"]["reference"] for row in View(snapshot=value).log.active.values()
                     if row["asset"] in selected and row["data"]["evidence"]["reference"]})
    paths = {}
    for key in sorted(selected):
        item = assets[key]
        path = project.location(key, item["suffix"])
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_size == item["size"]
                and file_hash(path, progress) == item["sha256"], "고정한 원본 또는 근거 영상의 지문이 다릅니다.")
        stamps[path] = stat_identity(info)
        paths[key] = path
    return paths


def _directory(path, names, stamps, writing):
    if writing:
        path.mkdir()
    else:
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode), "연속 입력 폴더에 링크를 사용할 수 없습니다.")
        stamps[path] = stat_identity(info)
        require({p.name for p in path.iterdir()} == set(names),
                f"연속 입력 폴더에 누락되거나 추가된 항목이 있습니다. {path.name}")


def _open(path, stamps, writing):
    if writing:
        return path.open("xb")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode), f"링크가 아닌 일반 파일을 확인하세요. {path.name}")
    stamps[path] = stat_identity(info)
    return path.open("rb")


def _transfer(handle, data, writing):
    if writing:
        handle.write(data)
    elif handle.read(len(data)) != data:
        name = Path(handle.name).name
        hint = (" 기존 자료를 보존하고 파일 변경과 앱 판본별 방향·촬영 시각 검사 차이를 확인하세요."
                if name == "truth.json" else "")
        raise ValueError(f"판본과 연속 입력 내용이 다릅니다. {name}{hint}")


def _sequence(value, item, samples, path, inputs, private, *, truth, progress, start, total, stamps, writing):
    asset, meta = item["id"], item["meta"]
    check_origin(meta, item["origin"])
    require(item["recipe"] is None and len(samples) == item["frames"] > 0, "원본 영상과 장수를 확인하세요.")
    index = Index.restore(meta, samples)
    clock = index.timeline
    source = dict(version=value["id"], asset=asset, group=value["groups"][asset],
                  sha256=item["sha256"], origin=item["origin"], stream=meta["stream"],
                  time_base=meta["base"], sar=meta["sar"], empty_packets=meta["empty_packets"],
                  codec=meta["codec"], b_frames=meta["b_frames"], reported_frames=meta["reported_frames"],
                  variable_pts_steps=clock.variable, estimated_tail=clock.estimated_tail,
                  warnings=meta["warnings"], capture=value["capture"].get(asset))

    with ExitStack() as stack:
        handles = {}
        for directory, names in ((inputs, INPUT), (private, PRIVATE)):
            _directory(directory, names, stamps, writing)
            for name in names:
                handles[name] = stack.enter_context(_open(directory / name, stamps, writing))
        hashes = {name: sha256() for name in handles}

        def transfer(name, data):
            _transfer(handles[name], data, writing)
            hashes[name].update(data)

        transfer("source.json", _line(source))
        transfer("truth.json", _line(truth))
        reader = stack.enter_context(Reader(path, index, cache_bytes=0))
        for i, current in enumerate(_times(samples, clock.base)):
            progress("연속 입력 저장" if writing else "연속 입력 대조", start + i + 1, total)
            transfer("time.jsonl", _line(current))
            transfer("timeline.jsonl", _line(dict(
                ordinal=i, pts=samples[i][0], duration_ticks=samples[i][1],
                display_time_s=str(clock.times[i]),
                display_duration_s=str(clock.boundary(i + 1) - clock.times[i]),
                estimated_time=clock.estimated(i))))
            rgb = reader.frame(i)
            if writing:
                encoded = zlib.compress(rgb, level=1)
                transfer("rgb.bin", len(encoded).to_bytes(4, "big"))
                transfer("rgb.bin", encoded)
            else:
                prefix, encoded, pixels = read_rgb(handles["rgb.bin"], meta["width"], meta["height"])
                require(np.array_equal(rgb, pixels), f"원본과 {i + 1}번째 장의 RGB 화소가 다릅니다.")
                hashes["rgb.bin"].update(prefix)
                hashes["rgb.bin"].update(encoded)
        if not writing:
            require(not any(f.read(1) for f in handles.values()), "연속 입력 끝에 추가 자료가 있습니다.")
    return {name: h.hexdigest() for name, h in hashes.items()}


def _process(folder, value, assets, paths, progress, stamps, *, writing=False, expected=None):
    # Build every path from the snapshot. Never use paths or counts from an external manifest.
    indices = {r["asset"]: r["samples"] for r in value["tables"]["frame_index"]}
    keys = {digest([FORMAT, value["id"], a])[:32]: a for a in value["stream_inputs"]}
    require(len(keys) == len(value["stream_inputs"]), "연속 입력 식별자가 중복되었습니다.")
    inputs, private = folder / "inputs", folder / "private"
    if not writing:
        _directory(folder, ("manifest.json", "inputs", "private"), stamps, writing)
    _directory(private, keys, stamps, writing)
    _directory(inputs, SPLITS, stamps, writing)
    by_split = {}
    for split in SPLITS:
        members = [key for key, a in keys.items() if value["assignment"][a] == split]
        _directory(inputs / split, members, stamps, writing)
        by_split[split] = dict(streams=len(members), frames=0)

    total = sum(assets[a]["frames"] for a in keys.values())
    streams, evidence, done = [], {}, 0
    view = View(snapshot=value)
    included = set(value["included"])
    for key, asset in sorted(keys.items()):
        split = value["assignment"][asset]
        require(split in SPLITS, "원본의 고정 분할이 잘못됐습니다.")
        item = assets[asset]
        files = _sequence(value, item, indices[asset], paths[asset], inputs / split / key, private / key,
                          truth=view.truth(asset, included), progress=progress, start=done, total=total,
                          stamps=stamps, writing=writing)
        # A public per-video truth hash would identify unmarked videos by equality.
        evidence[key] = {name: files.pop(name) for name in PRIVATE}
        streams.append(dict(key=key, split=split, width=item["meta"]["width"], height=item["meta"]["height"],
                            frames=item["frames"], files=files))
        by_split[split]["frames"] += item["frames"]
        done += item["frames"]

    manifest = _line(dict(format=FORMAT, snapshot_sha256=digest(value),
                          private_sha256=digest(evidence), streams=streams))
    require(len(manifest) <= MAX_MANIFEST, "연속 입력 목차가 64 MiB를 초과합니다.")
    with _open(folder / "manifest.json", stamps, writing) as handle:
        _transfer(handle, manifest, writing)
        require(writing or not handle.read(1), "연속 입력 목차 끝에 추가 자료가 있습니다.")
    pin = sha256(manifest).hexdigest()
    require(expected is None or pin == expected, "연속 입력 목차가 보관한 기준 지문과 다릅니다.")
    availability, warnings = view.log.availability(keys.values())
    return dict(version=value["id"], manifest_sha256=pin, frames=total, streams=len(keys),
                labels=len(value["included"]), by_split=by_split, availability=availability, warnings=warnings)


def _run(project, release, folder, progress, *, export=False, expected=None):
    before = project.catalog_stamp()
    value = snapshot(project, release)
    require(value["project"]["id"] == project.id, "이 프로젝트에서 고정한 판본이 아닙니다.")
    policy = Policy.from_dict(value["policy"])
    require(policy.task == "stream", "연속 입력 과제로 고정한 판본을 선택하세요.")
    assets = {a["id"]: a for a in value["tables"]["assets"]}
    require(value["stream_inputs"] and value["stream_inputs"] == sorted(stream_inputs(assets, policy)),
            "고정 판본의 연속 원본 목록을 확인하세요.")
    _guard(project, value)
    stamps = {}
    paths = _sources(project, value, assets, progress, stamps)
    if export:
        written = _process(folder, value, assets, paths, progress, stamps, writing=True)
        expected = written["manifest_sha256"]
    result = _process(folder, value, assets, paths, progress, stamps, expected=expected)
    progress("판본·사용 자격 재확인", 0, 1)
    _guard(project, value)
    progress("판본·사용 자격 재확인", 1, 1)
    check_files(stamps)
    require(before == project.catalog_stamp(), "연속 입력 작업 중 프로젝트가 변경됐습니다. 다시 확인하세요.")
    return result


def export_stream(project: Project, release: str, target: Path, progress=quiet) -> dict:
    """Publish only after verifying the entire staged copy against the frozen originals."""
    with new_folder(target) as folder:
        folder.chmod(0o700)
        return _run(project, release, folder, progress, export=True)


def verify_stream(project: Project, release: str, folder: Path, progress=quiet, *, expected=None) -> dict:
    """Verify all splits, private evidence, live eligibility and an optional external pin."""
    return _run(project, release, Path(folder).expanduser().absolute(), progress, expected=expected)
