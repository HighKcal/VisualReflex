"""Local display-coordinate checks for one specific slow-motion throwing clip.

Run from the checkout with PYTHONPATH=src .venv/bin/python -B scripts/check_motion_real.py
Only the yellow object is edited. This does not measure or label physical motion.
"""
from datetime import datetime, timezone
from fractions import Fraction
import json
from math import dist
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from visualreflex.edit import Motion, Recipe
from visualreflex.media import Reader, file_hash
from visualreflex.motion import Box, composite, interpolate, object_mask, suggest, suggest_color
from visualreflex.project import Project
from visualreflex.registration import match_plate
from visualreflex.render import render

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/real/Throwing-slowmotion-man2013.ogv"
DIGEST = "36407d7edaa0c2b8fc8c1072a033674a8a5d71aad636c60f9b6c07b433abf89d"
QA = ROOT / "artifacts/qa"
START, STOP, PLATE = 275, 301, 309  # zero-based source ordinals
SPAN = range(START, STOP)
H, W, GUARD = 340, 420, 148  # leave all rows containing people untouched


def box(cx, cy, w=18, h=14):
    return Box(cx - w / 2, cy - h / 2, w, h)


# Visually placed from enlarged patches, before fitting the intervening frames.
KEYS = {275: box(208.5, 136), 280: box(165, 131.5), 285: box(126, 126.5),
        290: box(90.5, 122.5), 295: box(52, 121), 300: box(14, 121)}
ROUTES = [("left", 80, 210, "1"), ("front", 210, 210, "1"),
          ("right", 340, 210, "1"), ("miss", 210, 438, "1"),
          ("front-fast", 210, 210, "2"), ("front-slow", 210, 210, "1/2")]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def yellow(rgb):
    r, g, b = rgb[:GUARD].astype(np.int16).transpose(2, 0, 1)
    return (r > 220) & (g > 208) & (r - b > 60) & (g - b > 60)


def centroid(rgb):
    n, _, stats, centers = cv2.connectedComponentsWithStats(yellow(rgb).astype(np.uint8))
    check(n > 1, "Missing yellow component")
    j = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    check(stats[j, cv2.CC_STAT_AREA] >= 30, "Yellow component is too small to score")
    return centers[j] + .5


def stats(values):
    return dict(mean=float(np.mean(values)), p95=float(np.percentile(values, 95)),
                maximum=float(np.max(values)))


def tile(title, rgb, magnify=1):
    if magnify != 1:
        rgb = cv2.resize(rgb, None, fx=magnify, fy=magnify, interpolation=cv2.INTER_NEAREST)
    strip = np.full((24, rgb.shape[1], 3), (25, 30, 39), np.uint8)
    cv2.putText(strip, title, (7, 17), cv2.FONT_HERSHEY_SIMPLEX, .46,
                (255, 232, 208), 1, cv2.LINE_AA)
    return np.vstack((strip, rgb))


def write_sheet(folder, name, rows):
    image = np.vstack([np.hstack(row) for row in rows])
    path = folder / f"throw-motion-{name}.png"
    check(cv2.imwrite(str(path), cv2.cvtColor(image, cv2.COLOR_RGB2BGR)), str(path))


def tracking(frames, times, observed, centers, folder):
    endpoints = {i: KEYS[i] for i in (START, STOP - 1)}
    two = {i: interpolate(endpoints, i, times) for i in SPAN}
    tracks = (("manual_6", observed), ("endpoints", two))
    errors = {name: stats([dist(centers[i], track[i].center) for i in SPAN])
              for name, track in tracks}
    unkeyed = {name: stats([dist(centers[i], track[i].center) for i in SPAN if i not in KEYS])
               for name, track in tracks}
    # Deliberately continue low-score chains to expose drift. None is adopted.
    runs, shots = {}, []
    for name, plate, restart in (("one_step", None, True), ("forced", None, False),
                                 ("forced_plate", frames[PLATE], False), ("color", None, False)):
        current = KEYS[START]
        rows, tiles = [], []
        for i in range(START + 1, STOP):
            seed = observed[i - 1] if restart else current
            if name == "color":
                current, score = suggest_color(frames[i - 1], frames[i], seed)
            else:
                current, score = suggest(frames[i - 1], frames[i], seed, plate=plate)
            rows.append(dict(frame=i + 1, center=current.center, score=float(score),
                             error=dist(centers[i], current.center)))
            if name in ("forced", "color") and i in (276, 282, 298, 300):
                left = max(0, round(centers[i][0]) - 45)
                crop = frames[i][78:GUARD, left:left + 100].copy()
                marks = [(two[i], (250, 125, 255)), (observed[i], (255, 132, 55)),
                         (current, (80, 208, 255) if name == "forced" else (72, 246, 158))]
                for mark, color in marks:
                    x, y = round(mark.x) - left, round(mark.y) - 78
                    cv2.rectangle(crop, (x, y), (x + round(mark.w), y + round(mark.h)), color)
                tiles.append(tile(f"{i + 1}   {name} score {score:.3f}", crop, 3))
        if tiles:
            shots.append(tiles)
        stop = next((j for j, r in enumerate(rows) if r["score"] < .5), len(rows))
        runs[name] = dict(first_stop=rows[stop]["frame"] if stop < len(rows) else None,
                          before_stop=stop, minimum_score=min(r["score"] for r in rows),
                          before_stop_error=stats([r["error"] for r in rows[:stop]]) if stop else None,
                          below_threshold=sum(r["score"] < .5 for r in rows),
                          error=stats([r["error"] for r in rows]), rows=rows)
    write_sheet(folder, "tracking", shots)
    return dict(error=errors, unkeyed_error=unkeyed, proposals=runs,
                yellow_centers=[c.tolist() for c in centers.values()])


def restoration(frames, observed, folder):
    blank = frames[PLATE]
    control, roundtrip = {}, {}
    erased, shots, shifts = {}, [], []
    counts = dict(input=0, tight=0, local=0, plate=0)
    for i, original in observed.items():
        rgb = frames[i]
        region = object_mask((H, W), original, feather=0).astype(np.uint8)
        mask = cv2.dilate(region, None, iterations=2).astype(bool)
        halo = cv2.dilate(region, None, iterations=4)[:GUARD].astype(bool)
        # Five frames later the yellow object has left this location. Cutting the
        # same hole in the exposed area gives us real pixels to compare against.
        held = frames[i + 5]
        check(not yellow(held)[halo].any(), f"{i + 6}: object in control patch")
        tight = composite(rgb, box(*original.center, 10, 8), None, padding=0)
        samples = {"input": rgb, "tight": tight}
        for name, plate in (("local", None), ("plate", blank)):
            samples[name] = composite(rgb, original, None, plate=plate)
            recovered = composite(held, original, None, plate=plate)
            restored = composite(rgb, original, original, plate=plate)
            check(np.array_equal(samples[name][~mask], rgb[~mask]), f"{name}: removal leaked")
            control.setdefault(name, []).append(cv2.absdiff(held, recovered)[mask])
            roundtrip.setdefault(name, []).append(cv2.absdiff(rgb, restored)[mask])
            samples[f"control {name}"] = recovered
            samples[f"restore {name}"] = restored
        for name in counts:
            counts[name] += int(yellow(samples[name])[halo].sum())
        erased[i] = samples["local"]
        # Search for integer global displacement only, without compensating it.
        score = cv2.matchTemplate(rgb[24:146, 16:344], blank[48:122, 40:320], cv2.TM_CCOEFF_NORMED)
        _, peak, _, (x, y) = cv2.minMaxLoc(score)
        shifts.append([x - 24, y - 24, peak])
        if i in (275, 282, 290, 292, 295, 300):
            x, y = (round(v) for v in original.center)
            x = max(20, x)
            patch = np.s_[y - 14:y + 14, x - 20:x + 20]
            cuts = [(f"{i + 1} input", rgb), ("too small", samples["tight"]),
                    ("inpaint", erased[i]), ("plate 310", samples["plate"]),
                    ("restore local", samples["restore local"]), (f"{i + 6} control", held),
                    ("control local", samples["control local"]), ("control plate", samples["control plate"])]
            shots.append([tile(t, image[patch], 4) for t, image in cuts])
    write_sheet(folder, "restoration", shots)
    return erased, dict(plate_frame=PLATE + 1, plate_xy_correlation=shifts,
                        yellow_pixels=counts, mask_pixels=sum(len(a) for a in control["local"]),
                        delayed_control={k: stats(np.concatenate(v)) for k, v in control.items()},
                        same_place={k: stats(np.concatenate(v)) for k, v in roundtrip.items()})


def plate_controls(frames, observed):
    """Measure recovery at visible control locations. No truth behind the ball."""
    guard = (0, GUARD, W, H - GUARD)
    protected = np.zeros((H, W), bool)
    protected[GUARD:] = True
    blank = frames[PLATE].copy()
    blank[protected] = (4, 2, 249)
    results = {}
    for case in ("temporal", "upper"):
        steps = []
        errors = {name: [] for name in ("local", "guarded_local", "fixed", "registered")}
        for i, original in observed.items():
            j = START + (i - START + 5) % len(SPAN) if case == "temporal" else i
            b = original if case == "temporal" else Box(original.x, original.y - 32, original.w, original.h)
            truth = frames[j]
            region = object_mask((H, W), b, feather=0).astype(np.uint8)
            hole = cv2.dilate(region, None, iterations=2).astype(bool)
            halo = cv2.dilate(region, None, iterations=4).astype(bool)
            check(not yellow(truth)[halo[:GUARD]].any() and not hole[protected].any(), "Invalid control")
            hidden = truth.copy()
            hidden[protected] = (0, 255, 0)
            hidden[hole] = (255, 220, 20)
            step = match_plate(hidden, blank, b, protection=guard)
            offset = None if isinstance(step, str) else step
            steps.append(dict(frame=j + 1, position_from=i + 1, shift=step))
            for name, options in (
                ("local", {}),
                ("guarded_local", dict(plate=blank, offsets=(None, None))),
                ("fixed", dict(plate=blank)),
                ("registered", dict(plate=blank, offsets=(offset, offset))),
            ):
                result = composite(hidden, b, None, occluder=protected, **options)
                check(np.array_equal(result[~hole], hidden[~hole]), f"{name}: mask leak")
                errors[name].append(cv2.absdiff(result, truth)[hole])
                if name == "registered":
                    aligned = result
            # Neither hidden colours nor the protected rows can influence
            # the match or restoration in the registered mode.
            altered, donor = hidden.copy(), blank.copy()
            altered[hole], altered[protected], donor[protected] = (0, 26, 255), (255, 0, 255), (244, 77, 11)
            check(match_plate(altered, donor, b, protection=guard) == step, "Unstable registration")
            repeat = composite(altered, b, None, occluder=protected, plate=donor, offsets=(offset, offset))
            check(np.array_equal(aligned[:GUARD], repeat[:GUARD]), "Invalid colour influence")
        results[case] = dict(steps=steps, mask_pixels=sum(len(a) for a in errors["local"]),
                             absolute_rgb={k: stats(np.concatenate(v)) for k, v in errors.items()})
    return results


def path_recipe(x0, x1, tempo):
    # Keep the path above the people. The miss exits through the right edge.
    target = {START: box(x0, 56), START + 13: box(.48 * x0 + .52 * x1, 76, 22.5, 17.5),
              STOP - 1: box(x1, 94, 31.5, 24.5)}
    motion = Motion("move", KEYS, target, tempo=tempo, occluder=(0, GUARD, W, H - GUARD),
                    methods={i: "manual" for i in KEYS})
    return Recipe(START, STOP, motion=motion)


def routes(project, asset, times, frames, observed, centers, erased, folder):
    results, shots, details = {}, [], []
    for name, x0, x1, tempo in ROUTES:
        recipe = path_recipe(x0, x1, tempo)
        target = recipe.motion.target
        result = render(project, asset, name, recipe)
        meta = json.loads(project.asset(result)["recipe"])
        check(meta["physical_truth"] == "invalid", "Unexpected physical label")
        mapping = project.mapping(result)
        index = project.index(result)
        check(index.timeline.times == tuple(Fraction(i, 30) for i in range(len(SPAN)))
              and index.timeline.end == Fraction(len(SPAN), 30), f"{name}: timing changed")
        errors, mapped, audit, row = [], [], [], []
        with Reader(project.path(result), index) as reader:
            for k, i in enumerate(SPAN):
                j = START + int(k * Fraction(tempo))
                if j >= STOP:
                    j = None
                check(mapping[k] == [i, j], f"{name}: wrong source mapping at {k}")
                image = reader.frame(k)
                check(np.array_equal(image[GUARD:], frames[i][GUARD:]), f"{name}: protected edit")
                diff = np.any(image != erased[i], axis=2)
                dest = interpolate(target, j, times) if j is not None else None
                record = dict(frame=i + 1, donor=None if j is None else j + 1, pixels=int(diff.sum()))
                if dest is None or dest.x >= W:
                    check(not diff.any(), f"{name}: unexpected object at {k}")
                    record["state"] = "elapsed" if dest is None else "outside"
                else:
                    inside = object_mask((H, W), dest, shape="rect", feather=0).astype(bool)
                    check(not diff[~inside].any(), f"{name}: edit outside target")
                    check(diff.any(), f"{name}: no object at {k}")
                    if dest.x + dest.w > W:
                        record["state"] = "clipped"
                    else:
                        position = centroid(image)
                        transformed = (np.array(dest.center) + (centers[j] - observed[j].center)
                                       * dest.w / observed[j].w)
                        errors.append(dist(position, dest.center))
                        mapped.append(dist(position, transformed))
                        record.update(state="full", target=dest.center, measured=position.tolist(),
                                      center_error=errors[-1], mapped_error=mapped[-1])
                        if name == "front" and k in (0, 7, 14, 19, 25):
                            x, y = (round(v) for v in dest.center)
                            crop = image[y - 18:y + 18, x - 21:x + 21]
                            details.append(tile(f"{i + 1}  width {dest.w:.1f}", crop, 5))
                audit.append(record)
                if k in (0, 12, 25):
                    donor = "-" if j is None else str(j + 1)
                    row.append(tile(f"{name}   frame {i + 1}   object {donor}", image[:GUARD]))
        shots.append(row)
        movie = folder / f"throw-motion-{name}.mov"
        movie.hardlink_to(project.path(result))
        results[name] = dict(recipe=meta["edit"], physical_truth=meta["physical_truth"],
                             sha256=file_hash(movie), full_frames=len(errors),
                             protected_pixels_unchanged=W * (H - GUARD) * len(SPAN),
                             center_error=stats(errors), mapped_error=stats(mapped), frames=audit)
    write_sheet(folder, "paths", shots)
    write_sheet(folder, "details", [details])
    return results


def main():
    from check import archive_sources, sources, snapshot

    check(file_hash(SOURCE) == DIGEST, "Unexpected input file")
    run = QA / "throw-motion" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run.mkdir(parents=True)
    print(f"기록 폴더 {run.relative_to(ROOT)}", flush=True)
    version = archive_sources(run)
    (run / "run.json").write_text(json.dumps(version, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with TemporaryDirectory(dir=run, prefix="stage-") as directory:
        folder = Path(directory)
        project = Project.create(folder / "project")
        asset = project.import_video(SOURCE)
        index = project.index(asset)
        timeline = index.timeline
        check((index.meta["width"], index.meta["height"], len(timeline)) == (W, H, 418),
              "Expected 420x340 visible crop and 418 decoded frames")
        check(timeline.times == tuple(Fraction(i, 30) for i in range(418)), "Unexpected times")
        with Reader(project.path(asset), index) as reader:
            frames = {i: reader.frame(i) for i in range(START, PLATE + 1)}
        observed = {i: interpolate(KEYS, i, timeline.times) for i in SPAN}
        centers = {i: centroid(frames[i]) for i in SPAN}
        paths = [Path(__file__).resolve()]
        paths += [ROOT / "src/visualreflex" / f"{n}.py" for n in
                  ("media", "timing", "motion", "registration", "edit", "effects", "render", "project")]
        report = dict(input=SOURCE.name, sha256=DIGEST, media=index.meta, frames=len(timeline),
                      python=platform.python_version(), cv2=cv2.__version__, numpy=np.__version__,
                      files={p.name: file_hash(p) for p in paths},
                      numbering="1-based in report, 0-based in recipe", protected_from_y=GUARD)
        report["tracking"] = tracking(frames, timeline.times, observed, centers, folder)
        erased, report["restoration"] = restoration(frames, observed, folder)
        report["plate_controls"] = plate_controls(frames, observed)
        report["routes"] = routes(project, asset, timeline.times, frames, observed, centers, erased, folder)
        check(file_hash(SOURCE) == DIGEST, "Source changed during verification")
        check(snapshot(sources()) == version["source_sha256"], "Sources changed during verification")
        summary = folder / "throw-motion-summary.json"
        summary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        for path in folder.glob("throw-motion-*"):
            path.rename(run / path.name)
        print(f"Verified {len(ROUTES)} routes x {len(SPAN)} frames. {run / summary.name}")


if __name__ == "__main__":
    main()
