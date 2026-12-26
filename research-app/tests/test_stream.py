"""Causal display clock, original footage, isolated consumer and integrity checks."""
from dataclasses import fields
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import zlib
from unittest.mock import patch

import numpy as np

from cli_support import CliCase
from support import sample
from visualreflex import stream_reader
from visualreflex.dataset import Policy, digest, plan
from visualreflex.media import Cancelled, Reader
from visualreflex.project import dumps
from visualreflex.releases import export_bundle, freeze, restore_bundle, snapshot
from visualreflex.stream_reader import read_rgb, replay
from visualreflex.streams import _times, export_stream, verify_stream
from visualreflex.study import stream_truth


def _read(path):
    return json.loads(path.read_bytes())


class StreamTests(CliCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "연속.vrstream"

    def publish(self, **options):
        self.plan = plan(self.p, Policy(task="stream", **options))
        self.version = freeze(self.p, "연속", self.plan)
        self.receipt = export_stream(self.p, self.version, self.folder)
        self.pin = self.receipt["manifest_sha256"]
        self.manifest = self.folder / "manifest.json"
        self.rows = _read(self.manifest)["streams"]
        self.first = self.rows[0]
        self.split = self.first["split"]
        self.inputs = self.folder / "inputs" / self.split / self.first["key"]
        self.private = self.folder / "private" / self.first["key"]

    def test_vfr_all_original_frames_unworked_and_three_splits(self):
        a, ref, c, d, edit, _ = self.scenario()
        unworked = self.original(4, h264=True, rotate=90, start=1500)
        self.publish()
        self.assertEqual((self.receipt["frames"], self.receipt["streams"], self.receipt["labels"]), (48, 4, 3))
        value = snapshot(self.p, self.version)
        self.assertEqual(set(value["stream_inputs"]), {a, c, d, unworked})
        self.assertEqual(sha256(self.manifest.read_bytes()).hexdigest(), self.pin)
        self.assertNotIn(ref, self.manifest.read_text())
        self.assertNotIn(edit, self.manifest.read_text())
        self.assertEqual(verify_stream(self.p, self.version, self.folder, expected=self.pin), self.receipt)
        for split in ("train", "val", "test"):
            recordings = []

            def begin():
                recordings.append([])
                return recordings[-1].append

            received = replay(self.folder, split, self.pin, begin)
            self.assertEqual(self.receipt["by_split"][split], dict(frames=received, streams=len(recordings)))
            self.assertGreater(received, 0)
            for row, frames in zip([r for r in self.rows if r["split"] == split], recordings, strict=True):
                private = self.folder / "private" / row["key"]
                source = _read(private / "source.json")
                asset = source["asset"]
                self.assertNotEqual(asset, row["key"])
                self.assertEqual(self.plan.assignment[asset], split)
                self.assertEqual(_read(private / "truth.json"), stream_truth(value, asset))
                self.assertEqual(set(row["files"]), {"rgb.bin", "time.jsonl"})
                if asset == unworked:
                    self.assertEqual(_read(private / "truth.json")["events"], [])
                self.assertIsNone(source["capture"])
                self.assertEqual([frame.ordinal for frame in frames], list(range(12)))
                index = self.p.index(asset)
                self.assertTrue(index.timeline.variable)
                ledger = list(map(json.loads, (private / "timeline.jsonl").read_bytes().splitlines()))
                with Reader(self.p.path(asset), index) as reference:
                    for frame in frames:
                        i = frame.ordinal
                        self.assertEqual({f.name for f in fields(frame)},
                                         {"ordinal", "rgb", "elapsed_pts_s", "pts_status"})
                        self.assertEqual(frame.pts_status, "observed")
                        self.assertEqual(frame.elapsed_pts_s, index.timeline.times[i])
                        self.assertEqual(ledger[i]["pts"], index.timeline.stamps[i].pts)
                        self.assertFalse(frame.rgb.flags.writeable)
                        np.testing.assert_array_equal(frame.rgb, reference.frame(i))

    def test_zero_labels_capture_missing_uncertain_and_restored_copy(self):
        a = self.original(1)
        self.p.update(a, origin="recording")
        clock = self.p.index(a).timeline
        rows = [[i, s.pts, "measured", 2**60 + 10*i, 2**60 + 10*i + 11, "검증용"] for i, s in enumerate(clock.stamps)]
        rows[1][2:] = ["missing", None, None, "누락"]
        rows[2][2:] = ["unknown", None, None, "측정 미상"]
        capture = dict(version=1, source_sha256=self.p.asset(a)["sha256"], stream=0,
                       time_base=str(clock.base), clock_id="테스트 시계", reference="exposure_start", rows=rows)
        capture["sha256"] = digest(capture)
        self.p.save_work(a, "capture", capture)
        self.publish()
        self.assertEqual(self.receipt["labels"], 0)
        self.assertEqual(_read(self.private / "source.json")["capture"], capture)
        for line in (self.inputs / "time.jsonl").read_bytes().splitlines():
            self.assertEqual(set(json.loads(line)), {"ordinal", "elapsed_pts_s", "pts_status"})
        archive = export_bundle(self.p, self.version, self.root / "복구.vrset")
        restored = restore_bundle(archive, self.root / "복구.vrstudio")
        self.assertEqual(verify_stream(restored, self.version, self.folder), self.receipt)
        self.assertEqual(export_stream(restored, self.version, self.root / "재출력"), self.receipt)
        self.p.save_work(a, "capture", None)
        with self.assertRaisesRegex(ValueError, "촬영 시계"):
            verify_stream(self.p, self.version, self.folder)

    def test_adding_a_short_event_does_not_change_a_single_input_byte(self):
        a = self.original(0)
        self.publish()
        self.approved(a, "사건", safe=True, start=4, stop=6, first_seen=None, track={})
        version = freeze(self.p, "검수", plan(self.p, Policy(task="stream")))
        folder = self.root / "주석 포함"
        result = export_stream(self.p, version, folder)
        self.assertEqual((result["labels"], result["frames"]), (1, 12))
        for name in ("rgb.bin", "time.jsonl"):
            new = next((folder / "inputs" / self.split).glob(f"*/{name}"))
            self.assertEqual(new.read_bytes(), (self.inputs / name).read_bytes())
        with self.assertRaises(ValueError):
            verify_stream(self.p, self.version, self.folder)

    def test_no_future_clock_even_when_first_or_middle_pts_is_missing(self):
        def schedule(*pts):
            return list(_times([[p, 42, False, 999] for p in pts], Fraction(1, 60)))

        prefix = (-5, -4, -4, None, -6)
        records = schedule(*prefix, 7)
        self.assertEqual(records[:-1], schedule(*prefix, 1000)[:-1])
        self.assertEqual([r["elapsed_pts_s"] for r in records], ["0", "1/60", None, None, None, "1/5"])
        self.assertEqual([r["pts_status"] for r in records],
                         ["observed", "observed", "duplicate", "missing", "regression", "observed"])
        self.assertEqual([r["pts_status"] for r in schedule(None, -2, -2, -3, 3)],
                         ["missing", "no_origin", "duplicate", "regression", "no_origin"])
        self.assertTrue(all(r["elapsed_pts_s"] is None for r in schedule(None, 60, 120)))

    def test_independent_reader_no_future_decoding_or_private_access(self):
        self.original(0, start=721)
        self.publish()
        (self.folder / "private").rename(self.root / "별도 보관")
        with patch.object(stream_reader, "read_rgb", wraps=read_rgb) as decoder:
            def consume(frame):
                self.assertEqual(decoder.call_count, frame.ordinal + 1)
                np.testing.assert_array_equal(frame.rgb, sample(frame.ordinal))

            self.assertEqual(replay(self.folder, self.split, self.pin, lambda: consume), 12)
        empty = next(s for s in ("train", "val", "test") if s != self.split)
        self.assertEqual(replay(self.folder, empty, self.pin, self.fail), 0)
        with self.assertRaises(ValueError):
            replay(self.folder, "../private", self.pin, self.fail)
        with self.assertRaises(ValueError):
            replay(self.folder, self.split, "0" * 64, self.fail)

    def test_rejects_changed_recording_before_first_callback_and_during_delivery(self):
        self.original(1)
        self.original(2)
        self.publish(ratios=(100, 0, 0))
        rgb = self.inputs.parent / self.rows[-1]["key"] / "rgb.bin"
        data = rgb.read_bytes()
        rgb.write_bytes(data[:-1])
        with self.assertRaisesRegex(ValueError, "지문"):
            replay(self.folder, self.split, self.pin, self.fail)
        rgb.write_bytes(data)
        seen = []

        def consume(frame):
            seen.append(frame.ordinal)
            with (self.inputs / "time.jsonl").open("ab") as file:
                file.write(b"!")

        with self.assertRaisesRegex(ValueError, "변경"):
            replay(self.folder, self.split, self.pin, lambda: consume)
        self.assertEqual(seen, [0])

    def test_consumer_cannot_change_manifest_an_earlier_file_or_selected_folder(self):
        self.original(1)
        self.original(2)
        self.publish(ratios=(100, 0, 0))
        for path in (self.manifest, self.inputs / "time.jsonl", self.inputs / "other", self.inputs.parent / "extra"):
            with self.subTest(file=path.name):
                saved = path.read_bytes() if path.exists() else None
                seen = []

                def consume(frame):
                    seen.append(frame.ordinal)
                    if len(seen) == self.receipt["frames"]:
                        path.write_bytes(b"changed")

                with self.assertRaisesRegex(ValueError, "변경"):
                    replay(self.folder, self.split, self.pin, lambda: consume)
                if saved is None:
                    path.unlink()
                else:
                    path.write_bytes(saved)
        to_move = self.folder / "private"
        self.assertEqual(replay(self.folder, self.split, self.pin,
                                lambda: lambda _: to_move.rename(self.root / "별도") if to_move.exists() else None), 24)

    def test_reader_rejects_impossible_prefix_status_and_duplicate_keys_even_with_matching_pin(self):
        self.original(1)
        self.publish()
        data = self.manifest.read_bytes().replace(b'{"format"', b'{"format":"other","format"', 1)
        self.manifest.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "중복"):
            replay(self.folder, self.split, sha256(data).hexdigest(), self.fail)
        path = self.inputs / "time.jsonl"
        lines = path.read_bytes().splitlines(keepends=True)
        for status in ("duplicate", "regression", "extra_key"):
            second = dict(ordinal=1, pts_status=status, elapsed_pts_s=None)
            lines[0] = b'{"ordinal":0,"pts_status":"missing","elapsed_pts_s":null}\n'
            lines[1] = ((dumps(second) + "\n").encode() if status != "extra_key" else
                        b'{"ordinal":1,"pts_status":"missing","pts_status":"no_origin","elapsed_pts_s":null}\n')
            path.write_bytes(b"".join(lines))
            self.first["files"]["time.jsonl"] = sha256(path.read_bytes()).hexdigest()
            doc = _read(self.manifest)
            doc["streams"] = self.rows
            self.manifest.write_text(dumps(doc))
            seen = []
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "상태|중복"):
                replay(self.folder, self.split, sha256(self.manifest.read_bytes()).hexdigest(), lambda: seen.append)
            self.assertEqual(len(seen), 1)

    def test_rehash_cannot_change_timestamps_truth_or_pixels(self):
        self.original(1)
        self.publish()
        original = self.manifest.read_bytes()
        paths = [*self.inputs.iterdir(), *self.private.iterdir()]
        for path in paths:
            with self.subTest(path=path.name):
                content = path.read_bytes()
                replacement = b"{}\n"
                if path.name == "rgb.bin":
                    block = zlib.compress(sample(0, variant=7))
                    end = 4 + int.from_bytes(content[:4], "big")
                    replacement = len(block).to_bytes(4, "big") + block + content[end:]
                path.write_bytes(replacement)
                doc = json.loads(original)
                if path.parent == self.private:
                    files = {p.name: sha256(p.read_bytes()).hexdigest() for p in self.private.iterdir()}
                    doc["private_sha256"] = digest({self.first["key"]: files})
                else:
                    doc["streams"][0]["files"][path.name] = sha256(replacement).hexdigest()
                self.manifest.write_text(dumps(doc) + "\n")
                with self.assertRaises(ValueError):
                    verify_stream(self.p, self.version, self.folder)
                self.manifest.write_bytes(original)
                path.write_bytes(content)
        self.assertEqual(verify_stream(self.p, self.version, self.folder), self.receipt)

    def test_rejects_links_surplus_entries_and_invalid_lengths(self):
        self.original(1)
        self.publish()
        extra = self.inputs / "미래 정답"
        extra.mkdir()
        with self.assertRaisesRegex(ValueError, "추가"):
            verify_stream(self.p, self.version, self.folder)
        with self.assertRaisesRegex(ValueError, "추가"):
            replay(self.folder, self.split, self.pin, self.fail)
        extra.rmdir()
        source = self.root / "복사"
        self.inputs.rename(source)
        self.inputs.symlink_to(source, target_is_directory=True)
        with self.assertRaises(ValueError):
            verify_stream(self.p, self.version, self.folder)
        with self.assertRaises(ValueError):
            replay(self.folder, self.split, self.pin, self.fail)
        for encoded in (b"", b"\xff"*4, zlib.compress(b"\0"*1000), zlib.compress(b"123") + b"junk",
                        zlib.compress(b"123")[:-1]):
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                read_rgb(BytesIO(len(encoded).to_bytes(4, "big") + encoded), 1, 1)
        with self.assertRaises(ValueError):
            read_rgb(BytesIO(b"\xff"*4), 1, 1)

    def test_reader_rejects_invalid_manifest_and_oversized_inputs_before_use(self):
        self.original(1)
        self.publish()
        original = self.manifest.read_bytes()
        for change in ({"key": "../private"}, {"frames": True}, {"height": 40_000_001},
                       {"split": "unknown"}, {"end": 10}):
            with self.subTest(change=change):
                doc = json.loads(original)
                doc["streams"][0].update(change)
                raw = (dumps(doc) + "\n").encode()
                self.manifest.write_bytes(raw)
                with self.assertRaises(ValueError):
                    replay(self.folder, self.split, sha256(raw).hexdigest(), self.fail)
        self.manifest.write_bytes(original)
        with (self.inputs / "time.jsonl").open("wb") as handle:
            handle.truncate(512 * 12 + 1)
        with self.assertRaisesRegex(ValueError, "크기"):
            replay(self.folder, self.split, self.pin, self.fail)

    def test_cancellation_current_rights_and_no_overwrite(self):
        a = self.original(0)
        self.publish()
        new = self.root / "새 폴더"

        def interrupt(phase, i, total):
            if phase == "연속 입력 대조" and i == 2:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            export_stream(self.p, self.version, new, interrupt)
        self.assertFalse(new.exists())
        self.assertEqual(list(self.root.glob(".vrstage-*")), [])
        with self.assertRaises(FileExistsError):
            export_stream(self.p, self.version, self.folder)
        with self.assertRaises(ValueError):
            export_stream(self.p, self.version, self.p.root / "출력")

        def revoke(phase, i, total):
            if phase == "연속 입력 대조" and i == 12:
                self.p.update(a, rights="pending")

        with self.assertRaisesRegex(ValueError, "사용권"):
            export_stream(self.p, self.version, new, revoke)
        self.assertFalse(new.exists())
        with self.assertRaisesRegex(ValueError, "사용권"):
            verify_stream(self.p, self.version, self.folder)

    def test_wrong_task_and_modified_media(self):
        a = self.original(2)
        self.approved(a, "시험")
        legacy = freeze(self.p, "구간", plan(self.p))
        with self.assertRaisesRegex(ValueError, "연속 입력"):
            export_stream(self.p, legacy, self.folder)
        self.publish()
        with self.p.path(a).open("ab") as media:
            media.write(b"changed")
        with self.assertRaisesRegex(ValueError, "지문"):
            verify_stream(self.p, self.version, self.folder)

    def test_cli_export_verify_and_example(self):
        self.original(3)
        version = freeze(self.p, "연속", plan(self.p, Policy(task="stream")))
        result = self.cli("stream", "export", "연속", "--out", self.folder)["result"]
        pin = result["manifest_sha256"]
        self.assertEqual(result["version"], version)
        self.assertEqual(self.cli("stream", "export", version, "--out", self.folder, status=4)["error"]["code"],
                         "already_exists")
        verify = ("stream", "verify", version, self.folder)
        self.assertTrue(self.cli(*verify, "--sha256", pin)["result"]["pinned"])
        self.assertFalse(self.cli(*verify)["result"]["pinned"])
        self.assertEqual(self.cli(*verify, "--sha256", "0"*64, status=5)["error"]["code"], "stream_invalid")
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        split = _read(self.folder / "manifest.json")["streams"][0]["split"]
        command = [scripts / "python", scripts / "read_stream.py", self.folder, "--split", split, "--sha256", pin]
        run = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("12장 읽음", run.stdout)
