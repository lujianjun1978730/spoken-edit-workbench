#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中文口播剪辑工作台 · 核心工具

把口播素材的逐字稿体检、生成剪辑计划、按计划剪切原声并对齐字幕。
仅依赖 Python 标准库，剪辑与校验调用系统 ffmpeg / ffprobe。

子命令：
  check  体检逐字稿：统计语速、口头禅、超长句、疑似重录句、时间问题
  plan   生成剪辑计划：划掉重录句、压缩停顿，输出计划 JSON + 审定稿 + 新字幕
  cut    按计划剪切原声（音频/视频），剪后用 ffprobe 校验时长
  demo   一键生成演示素材并跑通全流程，验证环境可用
"""

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

# 口头禅清单（按长度从长到短计数，避免「就是说」被「就是」重复计数）
FILLER_WORDS = ["就是说", "你知道吗", "怎么说呢", "那个", "就是", "然后", "其实",
                "反正", "对吧", "嗯", "啊", "呃", "哦"]

PUNCT_CHARS = "，。！？；：、…—·,.!?;:\"'“”‘’「」『』（）()《》〈〉【】[]{}<>|/~`@#$%^&*+=-"
PUNCT_RE = re.compile("[" + re.escape(PUNCT_CHARS) + r"\s]")


def clean_text(text):
    """去掉标点与空白，只留文字，用于字数统计与相似度比较。"""
    return PUNCT_RE.sub("", text or "")


def char_count(text):
    """统计有效字数（去掉标点空白后的字符数）。"""
    return len(clean_text(text))


def fmt_time(seconds):
    """秒数转 mm:ss.s 显示。"""
    seconds = max(0.0, float(seconds))
    m = int(seconds // 60)
    s = seconds - m * 60
    return "%02d:%05.2f" % (m, s)


def srt_time(seconds):
    """秒数转 SRT 时间格式 HH:MM:SS,mmm。"""
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds - h * 3600) // 60)
    s = seconds - h * 3600 - m * 60
    return ("%02d:%02d:%06.3f" % (h, m, s)).replace(".", ",")


def parse_srt_time(text):
    """SRT 时间字符串转秒数。"""
    text = text.strip().replace(",", ".")
    parts = text.split(":")
    if len(parts) == 3:
        h, m, s = parts
    elif len(parts) == 2:
        h, m, s = "0", parts[0], parts[1]
    else:
        raise ValueError("无法解析的时间：%s" % text)
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_srt(content):
    """解析 SRT 文本为 segments 列表。"""
    segments = []
    blocks = re.split(r"\n\s*\n", content.strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if not lines:
            continue
        time_line = None
        text_lines = []
        for ln in lines:
            if "-->" in ln:
                time_line = ln
            elif ln.isdigit() and time_line is None:
                continue
            else:
                text_lines.append(ln)
        if time_line is None:
            continue
        start_s, end_s = [p.strip() for p in time_line.split("-->")]
        segments.append({
            "start": round(parse_srt_time(start_s), 3),
            "end": round(parse_srt_time(end_s), 3),
            "text": "".join(text_lines).strip(),
        })
    return segments


def parse_json_transcript(content):
    """解析 JSON 逐字稿：segments 列表，每项含 start/end/text，也接受裸列表。"""
    data = json.loads(content)
    raw = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ValueError("JSON 逐字稿需要 segments 列表")
    segments = []
    for item in raw:
        segments.append({
            "start": round(float(item["start"]), 3),
            "end": round(float(item["end"]), 3),
            "text": str(item.get("text", "")).strip(),
        })
    return segments


def load_transcript(path):
    """按扩展名读取逐字稿，返回带 1 起序号的 segments。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    ext = os.path.splitext(path)[1].lower()
    if ext == ".srt":
        segments = parse_srt(content)
    elif ext == ".json":
        segments = parse_json_transcript(content)
    else:
        if content.lstrip().startswith(("{", "[")):
            segments = parse_json_transcript(content)
        else:
            segments = parse_srt(content)
    if not segments:
        raise ValueError("逐字稿为空或无法解析：%s" % path)
    for i, seg in enumerate(segments, 1):
        seg["index"] = i
    return segments


def segments_to_srt(segments):
    """segments 列表转 SRT 文本。"""
    out = []
    for i, seg in enumerate(segments, 1):
        out.append(str(i))
        out.append("%s --> %s" % (srt_time(seg["start"]), srt_time(seg["end"])))
        out.append(seg["text"])
        out.append("")
    return "\n".join(out)


def count_fillers(segments):
    """统计口头禅出现次数（长词优先并遮罩，避免重复计数）。"""
    counts = {}
    for seg in segments:
        text = seg["text"]
        for word in FILLER_WORDS:
            n = text.count(word)
            if n:
                counts[word] = counts.get(word, 0) + n
                text = text.replace(word, "　" * len(word))
    return counts


def find_duplicate_pairs(segments, threshold=0.72):
    """检测疑似重录句对：两句相似度超过阈值，建议保留后一句、划掉前一句。"""
    pairs = []
    cleaned = [clean_text(s["text"]) for s in segments]
    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            a, b = cleaned[i], cleaned[j]
            if len(a) < 4 or len(b) < 4:
                continue
            ratio = difflib.SequenceMatcher(None, a, b).ratio()
            if ratio > threshold:
                pairs.append({
                    "earlier": segments[i]["index"],
                    "later": segments[j]["index"],
                    "similarity": round(ratio, 3),
                    "earlier_text": segments[i]["text"],
                    "later_text": segments[j]["text"],
                    "suggestion": "建议保留第 %d 句，划掉第 %d 句" % (segments[j]["index"], segments[i]["index"]),
                })
    pairs.sort(key=lambda p: -p["similarity"])
    return pairs


def find_time_issues(segments):
    """检测时间重叠、倒序、时长异常。"""
    issues = []
    for k, seg in enumerate(segments):
        if seg["end"] <= seg["start"]:
            issues.append({"index": seg["index"], "type": "时长异常",
                           "detail": "第 %d 句结束时间不晚于开始时间（%.2f → %.2f）" % (seg["index"], seg["start"], seg["end"])})
        if k > 0:
            prev = segments[k - 1]
            if seg["start"] < prev["start"]:
                issues.append({"index": seg["index"], "type": "时间倒序",
                               "detail": "第 %d 句开始时间 %.2f 早于上一句 %.2f" % (seg["index"], seg["start"], prev["start"])})
            elif seg["start"] < prev["end"]:
                issues.append({"index": seg["index"], "type": "时间重叠",
                               "detail": "第 %d 句与上一句重叠 %.2f 秒" % (seg["index"], prev["end"] - seg["start"])})
    return issues


def analyze_transcript(segments, long_sentence_chars=25):
    """逐字稿体检：返回结构化报告。"""
    total_chars = sum(char_count(s["text"]) for s in segments)
    span = max(s["end"] for s in segments) - min(s["start"] for s in segments)
    speaking = sum(max(0.0, s["end"] - s["start"]) for s in segments)
    speech_rate = round(total_chars / (span / 60.0), 1) if span > 0 else 0.0
    long_sentences = [
        {"index": s["index"], "chars": char_count(s["text"]), "text": s["text"],
         "suggestion": "超过 %d 字，建议拆成两句或在字幕中拆分" % long_sentence_chars}
        for s in segments if char_count(s["text"]) > long_sentence_chars
    ]
    return {
        "sentence_count": len(segments),
        "total_chars": total_chars,
        "span_seconds": round(span, 2),
        "speaking_seconds": round(speaking, 2),
        "speech_rate_chars_per_min": speech_rate,
        "fillers": count_fillers(segments),
        "long_sentences": long_sentences,
        "duplicate_pairs": find_duplicate_pairs(segments),
        "time_issues": find_time_issues(segments),
    }


def split_subtitle_text(text, max_chars=18):
    """把一句话拆成单条不超过 max_chars 字的字幕条（先按标点拆，再合并/硬拆）。"""
    text = (text or "").strip()
    if not text:
        return []
    pieces = re.findall(r"[^，。！？；：、…,.!?;:]+[，。！？；：、…,.!?;:]*", text)
    pieces = [p.strip() for p in pieces if p.strip()]
    if not pieces:
        pieces = [text]
    chunks = []
    current = ""
    for piece in pieces:
        if char_count(piece) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            rest = piece
            while char_count(rest) > max_chars:
                cut = 0
                seen = 0
                for pos, ch in enumerate(rest):
                    if not PUNCT_RE.match(ch):
                        seen += 1
                    if seen == max_chars:
                        cut = pos + 1
                        break
                chunks.append(rest[:cut].strip())
                rest = rest[cut:].strip()
            current = rest
        elif char_count(current) + char_count(piece) <= max_chars:
            current += piece
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return [c for c in chunks if c]


def build_plan(segments, drop_indexes=None, auto_dedupe=False,
               max_pause=0.8, target_pause=0.35, subtitle_max_chars=18):
    """生成剪辑计划：保留段、删除段、新时间线映射、字幕条。"""
    drop_indexes = set(drop_indexes or [])
    reasons = {i: "手动划掉" for i in drop_indexes}
    if auto_dedupe:
        for pair in find_duplicate_pairs(segments):
            earlier = pair["earlier"]
            if earlier not in drop_indexes:
                drop_indexes.add(earlier)
                reasons[earlier] = "疑似重录句（与第 %d 句相似度 %.2f），自动划掉前句" % (pair["later"], pair["similarity"])
    kept = [s for s in segments if s["index"] not in drop_indexes]
    dropped = [s for s in segments if s["index"] in drop_indexes]
    if not kept:
        raise ValueError("全部句子都被划掉了，无法生成剪辑计划")
    kept_plan = []
    cursor = 0.0
    for pos, seg in enumerate(kept):
        duration = round(seg["end"] - seg["start"], 3)
        new_start = round(cursor, 3)
        new_end = round(cursor + duration, 3)
        pause_after = 0.0
        if pos < len(kept) - 1:
            nxt = kept[pos + 1]
            has_dropped_between = any(seg["index"] < d["index"] < nxt["index"] for d in dropped)
            if has_dropped_between:
                pause_after = target_pause
            else:
                original_pause = max(0.0, nxt["start"] - seg["end"])
                pause_after = target_pause if original_pause > max_pause else round(original_pause, 3)
        kept_plan.append({
            "index": seg["index"],
            "orig_start": seg["start"],
            "orig_end": seg["end"],
            "text": seg["text"],
            "new_start": new_start,
            "new_end": new_end,
            "pause_after": round(pause_after, 3),
        })
        cursor = new_end + pause_after
    estimated = round(kept_plan[-1]["new_end"], 3)
    subtitles = []
    for item in kept_plan:
        chunks = split_subtitle_text(item["text"], subtitle_max_chars)
        if not chunks:
            continue
        weights = [max(1, char_count(c)) for c in chunks]
        total_w = sum(weights)
        seg_dur = item["new_end"] - item["new_start"]
        t = item["new_start"]
        for k, chunk in enumerate(chunks):
            if k == len(chunks) - 1:
                end = item["new_end"]
            else:
                end = round(t + seg_dur * weights[k] / total_w, 3)
            subtitles.append({"start": round(t, 3), "end": end, "text": chunk,
                              "source_index": item["index"]})
            t = end
    return {
        "version": 1,
        "tool": "spoken-edit-workbench",
        "params": {"max_pause": max_pause, "target_pause": target_pause,
                   "auto_dedupe": auto_dedupe, "subtitle_max_chars": subtitle_max_chars},
        "original_span_seconds": round(max(s["end"] for s in segments) - min(s["start"] for s in segments), 3),
        "estimated_duration_seconds": estimated,
        "kept": kept_plan,
        "dropped": [{"index": d["index"], "orig_start": d["start"], "orig_end": d["end"],
                     "text": d["text"], "reason": reasons.get(d["index"], "划掉")} for d in dropped],
        "subtitles": subtitles,
    }


def plan_to_review_text(plan):
    """由剪辑计划生成审定稿文本。"""
    lines = []
    lines.append("审定稿（剪辑后口播文本）")
    lines.append("=" * 40)
    lines.append("原时长约 %.1f 秒，剪辑后预计 %.1f 秒，保留 %d 句，划掉 %d 句。"
                 % (plan["original_span_seconds"], plan["estimated_duration_seconds"],
                    len(plan["kept"]), len(plan["dropped"])))
    lines.append("")
    for item in plan["kept"]:
        lines.append("[%s] %s" % (fmt_time(item["new_start"]), item["text"]))
    if plan["dropped"]:
        lines.append("")
        lines.append("已划掉的句子：")
        for d in plan["dropped"]:
            lines.append("- 第 %d 句「%s」（%s）" % (d["index"], d["text"], d["reason"]))
    return "\n".join(lines) + "\n"


def require_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RuntimeError("找不到 %s，请先安装 ffmpeg" % tool)


def probe_media(path):
    """用 ffprobe 读取媒体信息：时长、是否有视频、音频采样率与声道、视频尺寸。"""
    require_ffmpeg()
    cmd = ["ffprobe", "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height,sample_rate,channels,r_frame_rate",
           "-of", "json", path]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError("ffprobe 读取失败：%s" % result.stderr.strip()[:300])
    data = json.loads(result.stdout)
    info = {"duration": float(data.get("format", {}).get("duration", 0) or 0),
            "has_video": False, "width": 0, "height": 0, "fps": 30,
            "sample_rate": 44100, "channels": 2}
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            info["has_video"] = True
            info["width"] = int(stream.get("width", 0) or 0)
            info["height"] = int(stream.get("height", 0) or 0)
            rate = stream.get("r_frame_rate", "30/1")
            try:
                num, den = rate.split("/")
                info["fps"] = round(float(num) / float(den)) if float(den) else 30
            except (ValueError, ZeroDivisionError):
                info["fps"] = 30
            if info["fps"] <= 0 or info["fps"] > 60:
                info["fps"] = 30
        elif stream.get("codec_type") == "audio":
            info["sample_rate"] = int(stream.get("sample_rate", 44100) or 44100)
            info["channels"] = int(stream.get("channels", 2) or 2)
    return info


def run_ffmpeg(cmd, what, cwd=None):
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        tail = (result.stderr or "")[-800:]
        raise RuntimeError("%s失败：\n%s" % (what, tail))
    return result


def cut_media(plan, media_path, out_path, burn_subtitles_srt=None):
    """按剪辑计划剪切拼接原声，返回校验报告。"""
    require_ffmpeg()
    info = probe_media(media_path)
    rate = info["sample_rate"]
    layout = "mono" if info["channels"] <= 1 else "stereo"
    kept = plan["kept"]
    if not kept:
        raise ValueError("剪辑计划没有保留段")
    filters = []
    concat_inputs = []
    for i, item in enumerate(kept):
        start, end = item["orig_start"], item["orig_end"]
        if info["has_video"]:
            filters.append("[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS,fps=%d,format=yuv420p[v%d]"
                           % (start, end, info["fps"], i))
            concat_inputs.append("[v%d][a%d]" % (i, i))
        pan_seg = "pan=mono|c0=c0" if layout == "mono" else "pan=stereo|c0=c0|c1=c1"
        filters.append("[0:a]atrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS,aresample=%d,%s,aformat=sample_fmts=s16:channel_layouts=%s:sample_rates=%d[a%d]"
                       % (start, end, rate, pan_seg, layout, rate, i))
        if not info["has_video"]:
            concat_inputs.append("[a%d]" % i)
        pause = item.get("pause_after", 0) or 0
        if pause > 0.01:
            if info["has_video"]:
                filters.append("color=c=black:s=%dx%d:r=%d:d=%.3f,format=yuv420p[vs%d]"
                               % (info["width"], info["height"], info["fps"], pause, i))
                concat_inputs.append("[vs%d][as%d]" % (i, i))
            pan_sil = "pan=mono|c0=c0" if layout == "mono" else "pan=stereo|c0=c0|c1=c0"
            filters.append("aevalsrc=0:s=%d:d=%.3f,aresample=%d,%s,aformat=sample_fmts=s16:channel_layouts=%s:sample_rates=%d[as%d]" % (rate, pause, rate, pan_sil, layout, rate, i))
            if not info["has_video"]:
                concat_inputs.append("[as%d]" % i)
    n = len(concat_inputs)
    if info["has_video"]:
        filters.append("%sconcat=n=%d:v=1:a=1[vout][aout]" % ("".join(concat_inputs), n))
        maps = ["-map", "[vout]", "-map", "[aout]"]
    else:
        filters.append("%sconcat=n=%d:v=0:a=1[aout]" % ("".join(concat_inputs), n))
        maps = ["-map", "[aout]"]
    ext = os.path.splitext(out_path)[1].lower()
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", media_path,
           "-filter_complex", ";".join(filters)] + maps
    if info["has_video"]:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-b:a", "160k"]
    elif ext == ".mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", "160k"]
    elif ext == ".wav":
        cmd += ["-c:a", "pcm_s16le"]
    elif ext in (".m4a", ".aac"):
        cmd += ["-c:a", "aac", "-b:a", "160k"]
    cmd.append(out_path)
    run_ffmpeg(cmd, "剪切拼接")
    burned = False
    if burn_subtitles_srt and info["has_video"]:
        with tempfile.TemporaryDirectory() as tmp:
            srt_copy = os.path.join(tmp, "subs.srt")
            shutil.copyfile(burn_subtitles_srt, srt_copy)
            tmp_out = os.path.join(tmp, "burned.mp4")
            run_ffmpeg(["ffmpeg", "-y", "-v", "error", "-i", os.path.abspath(out_path),
                        "-vf", "subtitles=subs.srt", "-c:a", "copy", tmp_out], "烧录字幕", cwd=tmp)
            shutil.copyfile(tmp_out, out_path)
            burned = True
    out_info = probe_media(out_path)
    estimated = plan["estimated_duration_seconds"]
    diff = round(abs(out_info["duration"] - estimated), 3)
    return {
        "output": out_path,
        "estimated_seconds": estimated,
        "actual_seconds": round(out_info["duration"], 3),
        "diff_seconds": diff,
        "within_tolerance": diff < 0.5,
        "burned_subtitles": burned,
        "has_video": info["has_video"],
    }


def cmd_check(args):
    segments = load_transcript(args.transcript)
    report = analyze_transcript(segments)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("逐字稿体检报告：%s" % args.transcript)
    print("-" * 50)
    print("句数：%d 句，总字数：%d 字" % (report["sentence_count"], report["total_chars"]))
    print("总时长：%.1f 秒（说话时长 %.1f 秒），语速约 %.0f 字/分钟"
          % (report["span_seconds"], report["speaking_seconds"], report["speech_rate_chars_per_min"]))
    if report["fillers"]:
        filler_text = "、".join("%s×%d" % (w, n) for w, n in sorted(report["fillers"].items(), key=lambda kv: -kv[1]))
        print("口头禅：%s" % filler_text)
    else:
        print("口头禅：未检出")
    if report["long_sentences"]:
        print("超长句（建议拆分）：")
        for item in report["long_sentences"]:
            print("  第 %d 句（%d 字）：%s" % (item["index"], item["chars"], item["text"]))
    if report["duplicate_pairs"]:
        print("疑似重录句对（建议保留后句、划掉前句）：")
        for pair in report["duplicate_pairs"]:
            print("  第 %d 句 ≈ 第 %d 句（相似度 %.2f）" % (pair["earlier"], pair["later"], pair["similarity"]))
            print("    前句：%s" % pair["earlier_text"])
            print("    后句：%s" % pair["later_text"])
    else:
        print("疑似重录句：未检出")
    if report["time_issues"]:
        print("时间问题：")
        for issue in report["time_issues"]:
            print("  [%s] %s" % (issue["type"], issue["detail"]))
    else:
        print("时间问题：未检出（无重叠、无倒序）")
    return 0


def parse_drop_list(text):
    if not text:
        return []
    result = []
    for part in re.split(r"[,，\s]+", text.strip()):
        if part:
            result.append(int(part))
    return result


def cmd_plan(args):
    segments = load_transcript(args.transcript)
    plan = build_plan(segments, drop_indexes=parse_drop_list(args.drop),
                      auto_dedupe=args.auto_dedupe, max_pause=args.max_pause,
                      target_pause=args.target_pause)
    base = os.path.splitext(os.path.basename(args.transcript))[0]
    outdir = args.outdir or "."
    os.makedirs(outdir, exist_ok=True)
    plan_path = args.out_plan or os.path.join(outdir, base + "_剪辑计划.json")
    text_path = args.out_text or os.path.join(outdir, base + "_审定稿.txt")
    srt_path = args.out_srt or os.path.join(outdir, base + "_字幕.srt")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    with open(text_path, "w", encoding="utf-8") as f:
        f.write(plan_to_review_text(plan))
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(segments_to_srt(plan["subtitles"]))
    summary = {
        "plan": plan_path, "review_text": text_path, "subtitles": srt_path,
        "kept": len(plan["kept"]), "dropped": len(plan["dropped"]),
        "original_span_seconds": plan["original_span_seconds"],
        "estimated_duration_seconds": plan["estimated_duration_seconds"],
        "subtitle_count": len(plan["subtitles"]),
        "dropped_detail": plan["dropped"],
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("剪辑计划已生成：")
        print("  计划文件：%s" % plan_path)
        print("  审定稿：%s" % text_path)
        print("  新字幕：%s（%d 条）" % (srt_path, len(plan["subtitles"])))
        print("  保留 %d 句，划掉 %d 句；原时长 %.1f 秒 → 预计 %.1f 秒"
              % (len(plan["kept"]), len(plan["dropped"]),
                 plan["original_span_seconds"], plan["estimated_duration_seconds"]))
        for d in plan["dropped"]:
            print("  划掉第 %d 句「%s」（%s）" % (d["index"], d["text"], d["reason"]))
    return 0


def cmd_cut(args):
    with open(args.plan, "r", encoding="utf-8") as f:
        plan = json.load(f)
    burn = None
    if args.burn_subtitles:
        burn = args.srt
        if not burn:
            candidate = os.path.splitext(args.plan)[0].replace("_剪辑计划", "_字幕") + ".srt"
            burn = candidate if os.path.exists(candidate) else None
        if not burn:
            raise RuntimeError("烧录字幕需要 SRT 文件：请用 --srt 指定字幕路径")
    report = cut_media(plan, args.media, args.output, burn_subtitles_srt=burn)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("剪辑完成：%s" % report["output"])
        print("预计时长 %.2f 秒，实际时长 %.2f 秒，相差 %.2f 秒（%s）"
              % (report["estimated_seconds"], report["actual_seconds"], report["diff_seconds"],
                 "校验通过" if report["within_tolerance"] else "超出 0.5 秒容差，请检查计划与素材"))
        if report["burned_subtitles"]:
            print("字幕已烧录进视频。")
    return 0 if report["within_tolerance"] else 1


def build_demo_material(outdir):
    """生成演示素材：不同音调的 wav 模拟口播 + 对应逐字稿（含重录句与长停顿）。"""
    require_ffmpeg()
    os.makedirs(outdir, exist_ok=True)
    script = [
        (440, 2.0, "大家好，今天我们来聊聊口播剪辑。"),
        (523, 2.2, "第一步，先把口播转成逐字稿。"),
        (587, 2.4, "第一步呢，先把口播转成逐字稿。"),
        (0, 2.5, None),
        (659, 3.0, "然后划掉重录的句子，嗯，保留说得最好的那一句。"),
        (784, 2.6, "最后调整停顿，加上字幕就完成了。"),
    ]
    filters = []
    labels = []
    segments = []
    cursor = 0.0
    for i, (freq, dur, text) in enumerate(script):
        if freq == 0:
            filters.append("aevalsrc=0:s=22050:d=%.3f[a%d]" % (dur, i))
        else:
            filters.append("sine=frequency=%d:sample_rate=22050:duration=%.3f[a%d]" % (freq, dur, i))
        labels.append("[a%d]" % i)
        if text:
            segments.append({"start": round(cursor, 3), "end": round(cursor + dur, 3), "text": text})
        cursor += dur
    filters.append("%sconcat=n=%d:v=0:a=1[aout]" % ("".join(labels), len(labels)))
    audio_path = os.path.join(outdir, "demo_原始口播.wav")
    run_ffmpeg(["ffmpeg", "-y", "-v", "error", "-filter_complex", ";".join(filters),
                "-map", "[aout]", "-c:a", "pcm_s16le", audio_path], "生成演示音频")
    transcript_path = os.path.join(outdir, "demo_逐字稿.json")
    with open(transcript_path, "w", encoding="utf-8") as f:
        json.dump({"segments": segments}, f, ensure_ascii=False, indent=2)
    return audio_path, transcript_path


def cmd_demo(args):
    outdir = args.outdir
    os.makedirs(outdir, exist_ok=True)
    print("演示开始：生成模拟口播素材…")
    audio_path, transcript_path = build_demo_material(outdir)
    print("演示素材：%s" % audio_path)
    print("演示逐字稿：%s" % transcript_path)
    print()
    print("【第一步】体检逐字稿")
    segments = load_transcript(transcript_path)
    report = analyze_transcript(segments)
    print("  句数 %d，总时长 %.1f 秒，语速约 %.0f 字/分钟"
          % (report["sentence_count"], report["span_seconds"], report["speech_rate_chars_per_min"]))
    for pair in report["duplicate_pairs"]:
        print("  检出疑似重录：第 %d 句 ≈ 第 %d 句（相似度 %.2f），建议保留后句"
              % (pair["earlier"], pair["later"], pair["similarity"]))
    if report["fillers"]:
        print("  口头禅：%s" % "、".join("%s×%d" % kv for kv in report["fillers"].items()))
    print()
    print("【第二步】生成剪辑计划（自动划掉重录前句 + 压缩长停顿）")
    plan = build_plan(segments, auto_dedupe=True, max_pause=0.8, target_pause=0.35)
    plan_path = os.path.join(outdir, "demo_剪辑计划.json")
    text_path = os.path.join(outdir, "demo_审定稿.txt")
    srt_path = os.path.join(outdir, "demo_字幕.srt")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    with open(text_path, "w", encoding="utf-8") as f:
        f.write(plan_to_review_text(plan))
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(segments_to_srt(plan["subtitles"]))
    print("  保留 %d 句，划掉 %d 句；预计时长 %.1f 秒（原 %.1f 秒）；字幕 %d 条"
          % (len(plan["kept"]), len(plan["dropped"]), plan["estimated_duration_seconds"],
             plan["original_span_seconds"], len(plan["subtitles"])))
    print()
    print("【第三步】按计划剪切原声并校验")
    out_path = os.path.join(outdir, "demo_剪辑后.wav")
    result = cut_media(plan, audio_path, out_path)
    print("  成品：%s" % out_path)
    print("  预计 %.2f 秒，实际 %.2f 秒，相差 %.2f 秒（%s）"
          % (result["estimated_seconds"], result["actual_seconds"], result["diff_seconds"],
             "校验通过" if result["within_tolerance"] else "校验未通过"))
    summary = {"audio": audio_path, "transcript": transcript_path, "plan": plan_path,
               "review_text": text_path, "subtitles": srt_path, "output": out_path,
               "check": {"duplicate_pairs": len(report["duplicate_pairs"]),
                         "fillers": report["fillers"]},
               "cut": result}
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    print()
    print("演示完成：环境可用，全流程跑通。" if result["within_tolerance"] else "演示未完全通过，请检查上方输出。")
    return 0 if result["within_tolerance"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="spoken_edit.py", description="中文口播剪辑工作台：逐字稿体检、剪辑计划、剪原声加字幕")
    sub = parser.add_subparsers(dest="command")
    p_check = sub.add_parser("check", help="体检逐字稿（SRT/JSON）：语速、口头禅、超长句、疑似重录句、时间问题")
    p_check.add_argument("transcript", help="逐字稿路径（.srt 或 .json）")
    p_check.add_argument("--json", action="store_true", help="以 JSON 输出机器可读报告")
    p_check.set_defaults(func=cmd_check)
    p_plan = sub.add_parser("plan", help="生成剪辑计划、审定稿与新字幕")
    p_plan.add_argument("transcript", help="逐字稿路径（.srt 或 .json）")
    p_plan.add_argument("--drop", default="", help="手动划掉的句号列表，如 3,5")
    p_plan.add_argument("--auto-dedupe", action="store_true", help="自动划掉疑似重录句的前句")
    p_plan.add_argument("--max-pause", type=float, default=0.8, help="停顿超过此秒数则压缩（默认 0.8）")
    p_plan.add_argument("--target-pause", type=float, default=0.35, help="压缩后的目标停顿秒数（默认 0.35）")
    p_plan.add_argument("--outdir", default="", help="输出目录（默认当前目录）")
    p_plan.add_argument("--out-plan", default="", help="剪辑计划 JSON 输出路径")
    p_plan.add_argument("--out-text", default="", help="审定稿文本输出路径")
    p_plan.add_argument("--out-srt", default="", help="新字幕 SRT 输出路径")
    p_plan.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    p_plan.set_defaults(func=cmd_plan)
    p_cut = sub.add_parser("cut", help="按剪辑计划剪切原声（音频或视频）")
    p_cut.add_argument("media", help="原始口播音频或视频路径")
    p_cut.add_argument("plan", help="剪辑计划 JSON 路径")
    p_cut.add_argument("-o", "--output", required=True, help="输出文件路径（另存新文件，不覆盖原素材）")
    p_cut.add_argument("--burn-subtitles", action="store_true", help="把字幕烧录进视频（仅视频输入）")
    p_cut.add_argument("--srt", default="", help="烧录用的字幕 SRT 路径")
    p_cut.add_argument("--json", action="store_true", help="以 JSON 输出校验报告")
    p_cut.set_defaults(func=cmd_cut)
    p_demo = sub.add_parser("demo", help="一键演示：生成模拟口播并跑通体检→计划→剪辑全流程")
    p_demo.add_argument("--outdir", default="demo-output", help="演示文件输出目录（默认 demo-output）")
    p_demo.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    p_demo.set_defaults(func=cmd_demo)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except (ValueError, RuntimeError, FileNotFoundError, KeyError) as exc:
        print("出错：%s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
