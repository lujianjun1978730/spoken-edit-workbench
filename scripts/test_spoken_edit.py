#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中文口播剪辑工作台 · 自测脚本

真实执行核心流程并逐项核对：逐字稿解析、体检检出、计划正确性、
字幕拆分、ffmpeg 真实剪辑与时长校验、演示全流程。
全部通过退出码 0，任一失败退出码 1。
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def load_module():
    spec = importlib.util.spec_from_file_location("spoken_edit", os.path.join(HERE, "spoken_edit.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


se = load_module()
RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("[%s] %s %s" % ("通过" if ok else "失败", name, detail))


def make_segments(rows):
    segments = []
    for i, (start, end, text) in enumerate(rows, 1):
        segments.append({"index": i, "start": start, "end": end, "text": text})
    return segments


def test_srt_roundtrip(tmp):
    segments = make_segments([
        (0.0, 2.5, "第一句话。"),
        (2.8, 5.0, "第二句话，带标点！"),
        (65.0, 68.25, "第三句话。"),
    ])
    path = os.path.join(tmp, "roundtrip.srt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(se.segments_to_srt(segments))
    back = se.load_transcript(path)
    ok = (len(back) == 3 and back[0]["text"] == "第一句话。"
          and abs(back[1]["start"] - 2.8) < 0.001 and abs(back[2]["end"] - 68.25) < 0.001)
    record("SRT 解析往返", ok, "条数=%d" % len(back))


def test_json_parse(tmp):
    path = os.path.join(tmp, "t.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"segments": [{"start": 0, "end": 1.5, "text": "你好。"}]}, f, ensure_ascii=False)
    back = se.load_transcript(path)
    ok = len(back) == 1 and back[0]["index"] == 1 and back[0]["text"] == "你好。"
    record("JSON 逐字稿解析", ok)


def test_check_detection():
    segments = make_segments([
        (0.0, 3.0, "今天我们来讲讲怎么剪口播。"),
        (3.3, 6.0, "第一步，把口播转成逐字稿。"),
        (6.2, 9.0, "第一步呢，把口播转成逐字稿。"),
        (9.5, 15.0, "嗯，那个，然后我们要把重录的句子划掉，再把停顿调整好，最后还要加上字幕，这样一整套流程就完整了。"),
        (14.0, 16.0, "这一句和上一句时间重叠了。"),
    ])
    report = se.analyze_transcript(segments)
    pairs = report["duplicate_pairs"]
    ok_pair = any(p["earlier"] == 2 and p["later"] == 3 and p["similarity"] > 0.72 for p in pairs)
    record("check 检出疑似重录句对", ok_pair,
           "句对=%s" % [(p["earlier"], p["later"], p["similarity"]) for p in pairs])
    fillers = report["fillers"]
    ok_filler = fillers.get("嗯", 0) >= 1 and fillers.get("那个", 0) >= 1 and fillers.get("然后", 0) >= 1
    record("check 统计口头禅", ok_filler, "口头禅=%s" % fillers)
    ok_long = any(item["index"] == 4 for item in report["long_sentences"])
    record("check 检出超长句", ok_long,
           "超长句=%s" % [i["index"] for i in report["long_sentences"]])
    ok_overlap = any(i["type"] == "时间重叠" and i["index"] == 5 for i in report["time_issues"])
    record("check 检出时间重叠", ok_overlap,
           "时间问题=%s" % [(i["index"], i["type"]) for i in report["time_issues"]])
    ok_rate = report["speech_rate_chars_per_min"] > 0 and report["sentence_count"] == 5
    record("check 语速与统计", ok_rate, "语速=%.0f字/分钟" % report["speech_rate_chars_per_min"])


def test_plan():
    segments = make_segments([
        (0.0, 2.0, "开场白第一句。"),
        (2.2, 4.2, "这是说错的一句。"),
        (4.4, 6.6, "这是说错的一句呢。"),
        (9.6, 12.0, "停顿很久之后的总结句。"),  # 与上一句间隔 3 秒长停顿
        (12.3, 14.0, "最后一句。"),
    ])
    plan = se.build_plan(segments, drop_indexes=[5], auto_dedupe=True,
                         max_pause=0.8, target_pause=0.35)
    kept_idx = [k["index"] for k in plan["kept"]]
    dropped_idx = sorted(d["index"] for d in plan["dropped"])
    record("plan 删除正确（自动去重+手动划掉）", kept_idx == [1, 3, 4] and dropped_idx == [2, 5],
           "保留=%s 划掉=%s" % (kept_idx, dropped_idx))
    monotonic = all(plan["kept"][i]["new_start"] < plan["kept"][i]["new_end"] <= plan["kept"][i + 1]["new_start"]
                    for i in range(len(plan["kept"]) - 1))
    record("plan 新时间线单调", monotonic,
           "时间线=%s" % [(k["new_start"], k["new_end"]) for k in plan["kept"]])
    # 第 3 句到第 4 句原停顿 3 秒 > 0.8，应压缩为 0.35
    pause_34 = [k for k in plan["kept"] if k["index"] == 3][0]["pause_after"]
    record("plan 长停顿压缩", abs(pause_34 - 0.35) < 0.001, "压缩后停顿=%.2f秒" % pause_34)
    # 预计时长 = 保留段时长之和 + 停顿之和
    recomputed = sum(k["orig_end"] - k["orig_start"] for k in plan["kept"]) + sum(k["pause_after"] for k in plan["kept"])
    record("plan 预计时长计算正确", abs(recomputed - plan["estimated_duration_seconds"]) < 0.01,
           "预计=%.2f秒 复算=%.2f秒" % (plan["estimated_duration_seconds"], recomputed))
    # 第 1 句到第 3 句之间有被划掉的第 2 句，停顿应为目标值
    pause_13 = [k for k in plan["kept"] if k["index"] == 1][0]["pause_after"]
    record("plan 划掉句后衔接停顿", abs(pause_13 - 0.35) < 0.001, "停顿=%.2f秒" % pause_13)


def test_subtitle_split():
    long_text = "这是一个比较长的句子，需要按照标点拆开，让每条字幕都不超过十八个字，观众看起来才不累。"
    chunks = se.split_subtitle_text(long_text, 18)
    ok_len = all(se.char_count(c) <= 18 for c in chunks) and len(chunks) >= 3
    record("字幕按标点拆分且单条不超18字", ok_len, "拆为%d条：%s" % (len(chunks), chunks))
    joined = se.clean_text("".join(chunks))
    record("字幕拆分不丢字", joined == se.clean_text(long_text))
    # 通过 plan 验证字幕时间单调且落在新时间线内
    segments = make_segments([(0.0, 8.0, long_text)])
    plan = se.build_plan(segments)
    subs = plan["subtitles"]
    ok_time = all(subs[i]["start"] < subs[i]["end"] <= subs[i + 1]["start"] + 0.001 for i in range(len(subs) - 1)) \
        and abs(subs[-1]["end"] - 8.0) < 0.01 and subs[0]["start"] == 0.0
    record("字幕时间按字数比例分配且单调", ok_time,
           "字幕=%s" % [(s["start"], s["end"]) for s in subs])


def test_cut_real(tmp):
    # 用 ffmpeg 生成 3 段音调音频（每段 2 秒，段间 0.3 秒静音），总长约 6.6 秒
    media = os.path.join(tmp, "src.wav")
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-filter_complex",
           "sine=frequency=440:sample_rate=22050:duration=2[a0];"
           "aevalsrc=0:s=22050:d=0.3[s0];"
           "sine=frequency=550:sample_rate=22050:duration=2[a1];"
           "aevalsrc=0:s=22050:d=0.3[s1];"
           "sine=frequency=660:sample_rate=22050:duration=2[a2];"
           "[a0][s0][a1][s1][a2]concat=n=5:v=0:a=1[aout]",
           "-map", "[aout]", "-c:a", "pcm_s16le", media]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    segments = make_segments([
        (0.0, 2.0, "第一段保留。"),
        (2.3, 4.3, "第二段划掉。"),
        (4.6, 6.6, "第三段保留。"),
    ])
    plan = se.build_plan(segments, drop_indexes=[2])
    out = os.path.join(tmp, "cut.wav")
    report = se.cut_media(plan, media, out)
    ok = report["within_tolerance"] and os.path.exists(out)
    record("cut 真实剪辑并校验时长", ok,
           "预计=%.2f秒 实际=%.2f秒 差=%.2f秒" % (report["estimated_seconds"], report["actual_seconds"], report["diff_seconds"]))
    # 划掉中段后应明显变短
    src_info = se.probe_media(media)
    record("cut 成品时长明显缩短", report["actual_seconds"] < src_info["duration"] - 1.5,
           "原=%.2f秒 成品=%.2f秒" % (src_info["duration"], report["actual_seconds"]))


def test_demo(tmp):
    outdir = os.path.join(tmp, "demo")
    result = subprocess.run([sys.executable, os.path.join(HERE, "spoken_edit.py"),
                             "demo", "--outdir", outdir],
                            capture_output=True, text=True)
    ok_run = result.returncode == 0 and "演示完成" in result.stdout
    record("demo 全流程跑通", ok_run, "退出码=%d" % result.returncode)
    expected = ["demo_原始口播.wav", "demo_逐字稿.json", "demo_剪辑计划.json",
                "demo_审定稿.txt", "demo_字幕.srt", "demo_剪辑后.wav"]
    ok_files = all(os.path.exists(os.path.join(outdir, name)) for name in expected)
    record("demo 产出文件齐全", ok_files)
    if ok_files:
        with open(os.path.join(outdir, "demo_剪辑计划.json"), encoding="utf-8") as f:
            plan = json.load(f)
        ok_dedupe = len(plan["dropped"]) == 1 and plan["dropped"][0]["index"] == 2
        record("demo 自动划掉重录前句", ok_dedupe,
               "划掉=%s" % [d["index"] for d in plan["dropped"]])
        ok_shorter = plan["estimated_duration_seconds"] < plan["original_span_seconds"] - 3
        record("demo 剪辑后时长缩短", ok_shorter,
               "原=%.1f秒 预计=%.1f秒" % (plan["original_span_seconds"], plan["estimated_duration_seconds"]))


def main():
    print("中文口播剪辑工作台 · 自测开始")
    print("-" * 50)
    with tempfile.TemporaryDirectory() as tmp:
        test_srt_roundtrip(tmp)
        test_json_parse(tmp)
        test_check_detection()
        test_plan()
        test_subtitle_split()
        test_cut_real(tmp)
        test_demo(tmp)
    print("-" * 50)
    failed = [name for name, ok in RESULTS if not ok]
    print("结果：%d 项通过，%d 项失败" % (len(RESULTS) - len(failed), len(failed)))
    if failed:
        print("失败项：%s" % "、".join(failed))
        return 1
    print("全部通过（失败 0 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
