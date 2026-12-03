"""Record game TCP payloads and framed messages without assuming a solo roster."""

import argparse
from collections import Counter
from contextlib import closing
import ctypes
from datetime import datetime, timezone
import json
import msvcrt
from pathlib import Path
import subprocess
import sys
import threading
import time

from live_capture import capture_events
from protocol import ROOT, STAGE, Stream, wire_keys


def now(stamp=None):
    moment = datetime.now(timezone.utc) if stamp is None else datetime.fromtimestamp(stamp, timezone.utc)
    return moment.astimezone().isoformat(timespec="milliseconds")


class Recorder:
    def __init__(self, output):
        self.output = output
        self.links = {}
        self.owners = {}
        self.streams = {}
        self.next_link = 1
        self.frames = Counter()
        self.segments = Counter()
        self.mark = 0

    def write(self, event, *, stamp=None, **fields):
        row = {"time": now(stamp), "event": event, **fields}
        self.output.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    def connections(self, table):
        current = {flow: game for game, paths in table.items() for flow in paths}
        for flow in list(self.links):
            if self.owners[flow] == current.get(flow):
                continue
            link = self.links.pop(flow)
            self.write("disconnect", link=link)
            for direction in (False, True):
                self.streams.pop((flow, direction), None)
        self.owners = current
        for game, paths in table.items():
            for flow in paths:
                if flow in self.links:
                    continue
                link = self.links[flow] = self.next_link
                self.next_link += 1
                self.write("connect", link=link, game=self.links[game],
                           path="client" if flow == game else "relay",
                           local_port=flow[1], remote_port=flow[3])

    def segment(self, flow, incoming, seq, data, stamp):
        link = self.links[flow]
        direction = "in" if incoming else "out"
        self.segments[direction] += 1
        self.write("segment", stamp=stamp, link=link, direction=direction, seq=seq, payload=data.hex())
        key = flow, incoming
        if key not in self.streams:
            self.streams[key] = Stream(incoming)
        for kind, body in self.streams[key].feed(seq, data):
            self.frames[direction] += 1
            self.write("message", stamp=stamp, link=link, direction=direction, kind=hex(kind),
                       size=len(body), body=body.hex())
            if incoming and kind == 0x12C:
                maps = wire_keys(STAGE, body)
                if maps:
                    print(f"链路 {link} 已录到开局地图 {maps[0][0].decode()}", flush=True)

    def keyboard(self, stop):
        while msvcrt.kbhit():
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                msvcrt.getwch()
            elif key == "\r":
                self.mark += 1
                self.write("mark", number=self.mark)
                print(f"已记标记 #{self.mark}")
            elif key.lower() == "q":
                stop.set()
                break


def record(port):
    folder = ROOT / "captures"
    folder.mkdir(exist_ok=True)
    path = folder / f"群体模拟-{datetime.now():%Y%m%d-%H%M%S-%f}.jsonl"
    stop = threading.Event()
    print(f"记录文件　{path}\n回车标记当前时刻，Q 或 Ctrl+C 停止。")
    with path.open("x", encoding="utf-8", buffering=1) as output:
        recorder = Recorder(output)
        recorder.write("start", version=1, port=port)
        status = None
        previous = None
        next_report = 0
        try:
            with closing(capture_events(stop, port)) as events:
                for event, value in events:
                    if event == "connections":
                        recorder.connections(value)
                    elif event == "segment":
                        recorder.segment(*value)
                    elif event == "source":
                        current = value or "等待卫戍协议对局"
                        if value in ("网卡", "套接字"):
                            current = f"已识别对局连接 · {value}录制中"
                        if current != status:
                            status = current
                            recorder.write("status", text=status)
                            print(status, flush=True)
                        if sys.stdin.isatty():
                            recorder.keyboard(stop)
                        if time.monotonic() >= next_report:
                            counts = (recorder.segments.total(), recorder.frames["out"],
                                      recorder.frames["in"])
                            if counts != previous and counts[0]:
                                print(f"链路合计　TCP 数据段 {counts[0]}　上行消息 {counts[1]}　下行消息 {counts[2]}")
                            previous = counts
                            next_report = time.monotonic() + 3
        except KeyboardInterrupt:
            pass
        except Exception as exc:
            recorder.write("error", text=str(exc))
            raise
        finally:
            recorder.write("end", segments=recorder.segments, messages=recorder.frames)
    print(f"记录已保存　{path}")


def summary(path):
    segments = Counter()
    messages = Counter()
    kinds = Counter()
    paths = {}
    first = last = None
    ended = False
    with path.open("rb") as source:
        for line in source:
            if not line.endswith(b"\n"):
                print("末行尚未写完，已统计之前的完整记录。")
                break
            row = json.loads(line)
            event = row["event"]
            first = first or row["time"]
            last = row["time"]
            if event == "connect":
                paths[row["link"]] = (row["path"], row["game"])
            elif event == "segment":
                segments[row["link"], row["direction"]] += 1
            elif event == "message":
                key = row["link"], row["direction"]
                messages[key] += 1
                kinds[row["link"], row["direction"], row["kind"]] += 1
            elif event == "mark":
                print(f"标记 #{row['number']}　{last}")
            elif event == "error":
                print(f"采集异常　{row['text']}")
            elif event == "end":
                ended = True
    print(f"{first or '—'} 至 {last or '—'}　{'已结束' if ended else '暂无结束记录'}")
    for link, (route, game) in paths.items():
        print(f"连接 {game} / 链路 {link}（{route}）")
        for direction, label in (("out", "上行"), ("in", "下行")):
            key = link, direction
            counts = " ".join(f"{kind}×{n}" for (l, d, kind), n in kinds.most_common()
                              if (l, d) == key)
            print(f"  {label}　数据段 {segments[key]}　消息 {messages[key]}　{counts}")


def main():
    parser = argparse.ArgumentParser(description="卫戍协议群体模拟只读录制")
    parser.add_argument("--port", type=int, help="仅检查指定远端 TCP 端口，默认自动识别")
    parser.add_argument("--summary", type=Path, metavar="JSONL", help="查看已录或在录文件")
    args = parser.parse_args()
    if args.summary:
        summary(args.summary)
        return
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("端口须为 1–65535")
    if not ctypes.windll.shell32.IsUserAnAdmin():
        params = subprocess.list2cmdline([str(Path(__file__).resolve()), *sys.argv[1:]])
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(ROOT), 1)
        if result <= 32:
            raise SystemExit("Windows 未授予采集权限。")
        return
    record(args.port)


if __name__ == "__main__":
    main()
