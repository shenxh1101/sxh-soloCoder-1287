#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import sys
import json
import argparse
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional, Dict, List, Tuple, Any

try:
    from mutagen import File as MutagenFile
    from mutagen.id3 import (
        ID3, TIT2, TPE1, TALB, TPOS, TDRC, TRCK, APIC,
        TCON, TCOM, TPE2, TPE3, TPE4, COMM, TXXX, USLT,
        Encoding
    )
    from mutagen.mp3 import MP3
    from mutagen.easyid3 import EasyID3
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False

try:
    import chardet
    CHARDET_AVAILABLE = True
except ImportError:
    CHARDET_AVAILABLE = False


@dataclass
class TrackInfo:
    artist: Optional[str] = None
    album: Optional[str] = None
    title: Optional[str] = None
    track_number: Optional[str] = None
    disc_number: Optional[str] = None
    year: Optional[str] = None
    genre: Optional[str] = None
    composer: Optional[str] = None
    album_artist: Optional[str] = None


@dataclass
class FileReport:
    filepath: str
    status: str = "pending"
    changes: Dict[str, Tuple[Optional[str], Optional[str]]] = field(default_factory=dict)
    skipped_reason: Optional[str] = None
    error: Optional[str] = None
    cover_embedded: bool = False


PRESET_RULES = {
    "artist_album_track": {
        "pattern": r"(?P<artist>[^\\/]+)[\\/](?P<album>[^\\/]+)[\\/](?:(?P<track>\d{1,3})[\s\-_.]+)?(?P<title>.+?)\.mp3$",
        "fields": {
            "artist": "artist",
            "album": "album",
            "title": "title",
            "track_number": "track"
        }
    },
    "album_artist_track": {
        "pattern": r"(?P<album>[^\\/]+)[\\/](?P<artist>[^\\/]+)[\\/](?:(?P<track>\d{1,3})[\s\-_.]+)?(?P<title>.+?)\.mp3$",
        "fields": {
            "artist": "artist",
            "album": "album",
            "title": "title",
            "track_number": "track"
        }
    },
    "artist_album_disc_track": {
        "pattern": r"(?P<artist>[^\\/]+)[\\/](?P<album>[^\\/]+)[\\/](?:CD|Disc|Disk)[\s_\-]?(?P<disc>\d+)[\\/](?:(?P<track>\d{1,3})[\s\-_.]+)?(?P<title>.+?)\.mp3$",
        "fields": {
            "artist": "artist",
            "album": "album",
            "title": "title",
            "track_number": "track",
            "disc_number": "disc"
        }
    },
    "track_title_artist": {
        "pattern": r"(?:(?P<track>\d{1,3})[\s\-_.]+)?(?P<title>.+?)\s*-\s*(?P<artist>[^\\/]+)\.mp3$",
        "fields": {
            "artist": "artist",
            "title": "title",
            "track_number": "track"
        }
    },
    "artist_title_only": {
        "pattern": r"(?P<artist>.+?)\s*-\s*(?P<title>.+?)\.mp3$",
        "fields": {
            "artist": "artist",
            "title": "title"
        }
    }
}


def detect_and_fix_encoding(text: str) -> str:
    if not text:
        return text
    try:
        encoded = text.encode('latin-1', errors='ignore')
        if CHARDET_AVAILABLE:
            detected = chardet.detect(encoded)
            if detected and detected.get('encoding') and detected.get('confidence', 0) > 0.6:
                enc = detected['encoding']
                try:
                    decoded = encoded.decode(enc)
                    if decoded != text and all(ord(c) < 128 or '\u4e00' <= c <= '\u9fff' for c in decoded):
                        return decoded
                except (UnicodeDecodeError, LookupError):
                    pass
        for enc in ['gbk', 'gb2312', 'gb18030', 'big5', 'shift_jis', 'euc-kr']:
            try:
                decoded = encoded.decode(enc)
                has_chinese = any('\u4e00' <= c <= '\u9fff' for c in decoded)
                if has_chinese and decoded != text:
                    return decoded
            except (UnicodeDecodeError, LookupError):
                continue
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return text


def parse_with_custom_rule(filepath: str, rule_pattern: str,
                           field_mapping: Dict[str, str]) -> Optional[TrackInfo]:
    match = re.search(rule_pattern, filepath, re.IGNORECASE)
    if not match:
        return None
    groups = match.groupdict()
    info = TrackInfo()
    for attr, group_name in field_mapping.items():
        if group_name in groups and groups[group_name]:
            value = groups[group_name].strip()
            value = value.strip('_-_. ')
            if attr == 'track_number' or attr == 'disc_number':
                value = re.sub(r'^0+', '', value) or '0'
            setattr(info, attr, value)
    return info


def parse_with_preset(filepath: str, rule_name: str) -> Optional[TrackInfo]:
    rule = PRESET_RULES.get(rule_name)
    if not rule:
        return None
    return parse_with_custom_rule(filepath, rule['pattern'], rule['fields'])


def auto_parse(filepath: str) -> TrackInfo:
    info = TrackInfo()
    path = Path(filepath)
    filename = path.stem
    parts = path.parts
    match = re.match(r'^(\d{1,3})[\s\-_.]+(.+)$', filename)
    if match:
        track_str, title_str = match.groups()
        info.track_number = re.sub(r'^0+', '', track_str) or '0'
        rest = title_str
    else:
        rest = filename
    dash_parts = re.split(r'\s*-\s*', rest, maxsplit=2)
    if len(dash_parts) >= 2:
        info.title = dash_parts[-1].strip('_-_. ')
        info.artist = dash_parts[0].strip('_-_. ')
    else:
        info.title = rest.strip('_-_. ')
    if len(parts) >= 3:
        info.artist = info.artist or parts[-3].strip('_-_. ')
    if len(parts) >= 2:
        parent = parts[-2].strip()
        album_match = re.match(r'^(.+?)(?:\s*[\(\[\{]\d{4}[\)\]\}])?$', parent)
        if album_match:
            info.album = album_match.group(1).strip('_-_. ')
        disc_match = re.search(r'(?:CD|Disc|Disk)[\s_\-]?(\d+)', parent, re.IGNORECASE)
        if disc_match:
            info.disc_number = disc_match.group(1)
    return info


def find_cover_image(folder: str) -> Optional[str]:
    candidates = ['cover.jpg', 'cover.jpeg', 'cover.png',
                  'folder.jpg', 'folder.jpeg', 'folder.png',
                  'AlbumArt.jpg', 'AlbumArt.jpg',
                  'front.jpg', 'front.jpeg', 'front.png']
    lower_map = {}
    try:
        for entry in os.listdir(folder):
            lower_map[entry.lower()] = os.path.join(folder, entry)
    except OSError:
        return None
    for name in candidates:
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    for ext in ['.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp']:
        for fname, fpath in lower_map.items():
            if fname.endswith(ext):
                try:
                    size = os.path.getsize(fpath)
                    if size > 5000:
                        return fpath
                except OSError:
                    continue
    return None


def get_mime_type(filepath: str) -> str:
    ext = os.path.splitext(filepath)[1].lower()
    mapping = {
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.bmp': 'image/bmp',
        '.gif': 'image/gif',
        '.webp': 'image/webp'
    }
    return mapping.get(ext, 'image/jpeg')


def has_existing_tag(id3_tags, field_name: str) -> bool:
    mapping = {
        'title': 'TIT2',
        'artist': 'TPE1',
        'album': 'TALB',
        'track_number': 'TRCK',
        'disc_number': 'TPOS',
        'year': 'TDRC',
        'genre': 'TCON',
        'composer': 'TCOM',
        'album_artist': 'TPE2'
    }
    tag_key = mapping.get(field_name)
    if not tag_key:
        return False
    frame = id3_tags.get(tag_key)
    if frame is None:
        return False
    val = str(frame)
    return bool(val and val.strip())


def has_existing_cover(id3_tags) -> bool:
    return any(isinstance(frame, APIC) for frame in id3_tags.values())


def get_existing_value(id3_tags, field_name: str) -> Optional[str]:
    mapping = {
        'title': 'TIT2',
        'artist': 'TPE1',
        'album': 'TALB',
        'track_number': 'TRCK',
        'disc_number': 'TPOS',
        'year': 'TDRC',
        'genre': 'TCON',
        'composer': 'TCOM',
        'album_artist': 'TPE2'
    }
    tag_key = mapping.get(field_name)
    if not tag_key:
        return None
    frame = id3_tags.get(tag_key)
    if frame is None:
        return None
    val = str(frame)
    return val if val and val.strip() else None


def apply_value(id3_tags, field_name: str, value: str):
    if not value:
        return
    frame_classes = {
        'title': TIT2,
        'artist': TPE1,
        'album': TALB,
        'track_number': TRCK,
        'disc_number': TPOS,
        'year': TDRC,
        'genre': TCON,
        'composer': TCOM,
        'album_artist': TPE2
    }
    FrameClass = frame_classes.get(field_name)
    if not FrameClass:
        return
    try:
        id3_tags.delall(FrameClass.__name__)
    except Exception:
        pass
    id3_tags.add(FrameClass(encoding=Encoding.UTF8, text=[value]))


def process_single_file(filepath: str, args,
                        cover_cache: Dict[str, Optional[str]]) -> FileReport:
    report = FileReport(filepath=filepath)
    try:
        abs_path = os.path.abspath(filepath)
        rule_name = args.rule
        custom_pattern = args.pattern
        custom_fields_raw = args.fields
        custom_fields = {}
        if custom_fields_raw:
            for pair in custom_fields_raw:
                if '=' in pair:
                    k, v = pair.split('=', 1)
                    custom_fields[k.strip()] = v.strip()
        parsed_info = None
        if custom_pattern:
            field_map = custom_fields or {'artist': 'artist', 'album': 'album',
                                          'title': 'title', 'track_number': 'track'}
            parsed_info = parse_with_custom_rule(abs_path, custom_pattern, field_map)
        elif rule_name and rule_name in PRESET_RULES:
            parsed_info = parse_with_preset(abs_path, rule_name)
        if parsed_info is None:
            parsed_info = auto_parse(abs_path)
        if args.fix_encoding:
            for attr in ['artist', 'album', 'title', 'genre', 'composer', 'album_artist']:
                val = getattr(parsed_info, attr)
                if val:
                    setattr(parsed_info, attr, detect_and_fix_encoding(val))
        if not MUTAGEN_AVAILABLE:
            report.error = "mutagen库未安装，请运行: pip install mutagen"
            report.status = "error"
            return report
        try:
            audio = MP3(abs_path, ID3=ID3)
        except Exception:
            audio = MutagenFile(abs_path)
            if audio is None:
                report.error = "无法识别的文件格式"
                report.status = "error"
                return report
        if audio.tags is None:
            audio.add_tags()
        id3 = audio.tags
        if args.fix_encoding:
            for key, frame in list(id3.items()):
                if hasattr(frame, 'text'):
                    new_texts = []
                    changed = False
                    for text in frame.text:
                        if isinstance(text, str):
                            fixed = detect_and_fix_encoding(text)
                            if fixed != text:
                                changed = True
                                new_texts.append(fixed)
                            else:
                                new_texts.append(text)
                        else:
                            new_texts.append(text)
                    if changed:
                        frame.text = new_texts
                        if hasattr(frame, 'encoding'):
                            frame.encoding = Encoding.UTF8
        tag_fields = ['title', 'artist', 'album', 'track_number',
                      'disc_number', 'year', 'genre', 'composer', 'album_artist']
        if args.default_artist and not parsed_info.artist:
            parsed_info.artist = args.default_artist
        if args.default_album and not parsed_info.album:
            parsed_info.album = args.default_album
        if args.default_genre and not parsed_info.genre:
            parsed_info.genre = args.default_genre
        if args.default_year and not parsed_info.year:
            parsed_info.year = args.default_year
        for field in tag_fields:
            new_value = getattr(parsed_info, field)
            if not new_value:
                continue
            old_value = get_existing_value(id3, field)
            if args.fix_encoding and old_value:
                fixed_old = detect_and_fix_encoding(old_value)
                if fixed_old != old_value:
                    apply_value(id3, field, fixed_old)
                    report.changes[field] = (old_value, fixed_old)
                    continue
            has_old = has_existing_tag(id3, field)
            if has_old and old_value == new_value:
                continue
            if has_old and not args.overwrite:
                continue
            apply_value(id3, field, new_value)
            report.changes[field] = (old_value, new_value)
        if args.embed_cover:
            cover_path = None
            folder = os.path.dirname(abs_path)
            if folder in cover_cache:
                cover_path = cover_cache[folder]
            else:
                cover_path = find_cover_image(folder)
                cover_cache[folder] = cover_path
            if cover_path:
                need_embed = True
                if has_existing_cover(id3) and not args.overwrite_cover:
                    need_embed = False
                if need_embed:
                    try:
                        with open(cover_path, 'rb') as f:
                            cover_data = f.read()
                        mime = get_mime_type(cover_path)
                        for key in list(id3.keys()):
                            if key.startswith('APIC'):
                                id3.delall(key)
                        id3.add(APIC(
                            encoding=Encoding.UTF8,
                            mime=mime,
                            type=3,
                            desc='Cover',
                            data=cover_data
                        ))
                        report.cover_embedded = True
                    except Exception as e:
                        report.error = f"封面嵌入失败: {e}"
        changes_count = len(report.changes)
        if changes_count > 0 or report.cover_embedded:
            if not args.dry_run:
                try:
                    audio.save(v2_version=3)
                    report.status = "modified"
                except Exception as e:
                    report.error = f"保存失败: {e}"
                    report.status = "error"
            else:
                report.status = "dry_run"
        else:
            report.status = "skipped"
            if not any(getattr(parsed_info, f) for f in tag_fields):
                report.skipped_reason = "未解析到任何标签信息"
            elif report.changes:
                pass
            else:
                report.skipped_reason = "所有标签已存在且匹配"
    except Exception as e:
        report.status = "error"
        report.error = f"处理异常: {str(e)}"
    return report


def scan_mp3_files(root_dir: str, recursive: bool = True) -> List[str]:
    mp3_files = []
    if recursive:
        for dirpath, _, filenames in os.walk(root_dir):
            for fname in filenames:
                if fname.lower().endswith('.mp3'):
                    mp3_files.append(os.path.join(dirpath, fname))
    else:
        try:
            for fname in os.listdir(root_dir):
                fpath = os.path.join(root_dir, fname)
                if os.path.isfile(fpath) and fname.lower().endswith('.mp3'):
                    mp3_files.append(fpath)
        except OSError:
            pass
    return sorted(mp3_files)


def generate_html_report(reports: List[FileReport], output_path: str):
    total = len(reports)
    modified = sum(1 for r in reports if r.status == "modified")
    dry_run = sum(1 for r in reports if r.status == "dry_run")
    skipped = sum(1 for r in reports if r.status == "skipped")
    errors = sum(1 for r in reports if r.status == "error")
    cover_count = sum(1 for r in reports if r.cover_embedded)
    field_names_cn = {
        'title': '曲名', 'artist': '歌手', 'album': '专辑',
        'track_number': '曲目编号', 'disc_number': '碟片编号',
        'year': '年份', 'genre': '流派', 'composer': '作曲家',
        'album_artist': '专辑艺术家'
    }
    status_colors = {
        "modified": "#28a745",
        "dry_run": "#17a2b8",
        "skipped": "#6c757d",
        "error": "#dc3545",
        "pending": "#ffc107"
    }
    rows_html = []
    for r in reports:
        color = status_colors.get(r.status, "#333")
        changes_html = ""
        if r.changes:
            parts = []
            for field, (old, new) in r.changes.items():
                fname = field_names_cn.get(field, field)
                parts.append(f"<b>{fname}</b>: {old or '(空)'} → {new}")
            changes_html = "<br>".join(parts)
        if r.cover_embedded:
            if changes_html:
                changes_html += "<br>"
            changes_html += "<b>封面图片</b>: 已嵌入"
        error_html = f'<div style="color:#dc3545;margin-top:4px;">错误: {r.error}</div>' if r.error else ""
        skip_html = f'<div style="color:#856404;margin-top:4px;">原因: {r.skipped_reason}</div>' if r.skipped_reason else ""
        rows_html.append(f"""
        <tr>
            <td style="padding:8px;border:1px solid #ddd;max-width:350px;word-break:break-all;">
                {r.filepath}
            </td>
            <td style="padding:8px;border:1px solid #ddd;text-align:center;">
                <span style="color:{color};font-weight:bold;">{r.status.upper()}</span>
            </td>
            <td style="padding:8px;border:1px solid #ddd;">{changes_html or '-'}{error_html}{skip_html}</td>
        </tr>
        """)
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>MP3标签处理报告</title>
<style>
body {{ font-family: "Microsoft YaHei", Arial, sans-serif; margin: 20px; background: #f8f9fa; }}
h1 {{ color: #333; border-bottom: 2px solid #007bff; padding-bottom: 10px; }}
.summary {{ display: flex; gap: 15px; margin: 20px 0; flex-wrap: wrap; }}
.stat-card {{ background: white; padding: 15px 25px; border-radius: 8px;
    box-shadow: 0 2px 4px rgba(0,0,0,0.1); text-align: center; min-width: 120px; }}
.stat-num {{ font-size: 28px; font-weight: bold; color: #007bff; }}
.stat-label {{ color: #666; margin-top: 5px; font-size: 14px; }}
.modified .stat-num {{ color: #28a745; }}
.errors .stat-num {{ color: #dc3545; }}
.skipped .stat-num {{ color: #6c757d; }}
.dry .stat-num {{ color: #17a2b8; }}
.cover .stat-num {{ color: #fd7e14; }}
table {{ width: 100%; border-collapse: collapse; background: white;
    box-shadow: 0 2px 4px rgba(0,0,0,0.1); margin-top: 20px; }}
th {{ background: #007bff; color: white; padding: 12px 8px; text-align: left; }}
tr:hover {{ background: #f5f5f5; }}
.footer {{ margin-top: 30px; color: #666; font-size: 12px; text-align: center; }}
</style>
</head>
<body>
<h1>MP3标签批量处理报告</h1>
<div class="summary">
    <div class="stat-card"><div class="stat-num">{total}</div><div class="stat-label">总文件数</div></div>
    <div class="stat-card modified"><div class="stat-num">{modified}</div><div class="stat-label">已修改</div></div>
    <div class="stat-card dry"><div class="stat-num">{dry_run}</div><div class="stat-label">试运行</div></div>
    <div class="stat-card skipped"><div class="stat-num">{skipped}</div><div class="stat-label">已跳过</div></div>
    <div class="stat-card errors"><div class="stat-num">{errors}</div><div class="stat-label">错误</div></div>
    <div class="stat-card cover"><div class="stat-num">{cover_count}</div><div class="stat-label">封面嵌入</div></div>
</div>
<table>
<thead><tr><th>文件路径</th><th>状态</th><th>变更详情</th></tr></thead>
<tbody>
{''.join(rows_html)}
</tbody>
</table>
<div class="footer">生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
</body>
</html>"""
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)


def generate_json_report(reports: List[FileReport], output_path: str):
    data = {
        "generated_at": datetime.now().isoformat(),
        "summary": {
            "total": len(reports),
            "modified": sum(1 for r in reports if r.status == "modified"),
            "dry_run": sum(1 for r in reports if r.status == "dry_run"),
            "skipped": sum(1 for r in reports if r.status == "skipped"),
            "error": sum(1 for r in reports if r.status == "error"),
            "covers_embedded": sum(1 for r in reports if r.cover_embedded)
        },
        "files": []
    }
    for r in reports:
        entry = {
            "filepath": r.filepath,
            "status": r.status,
            "changes": {k: {"old": v[0], "new": v[1]} for k, v in r.changes.items()},
            "cover_embedded": r.cover_embedded
        }
        if r.error:
            entry["error"] = r.error
        if r.skipped_reason:
            entry["skipped_reason"] = r.skipped_reason
        data["files"].append(entry)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def print_console_report(reports: List[FileReport]):
    total = len(reports)
    modified = sum(1 for r in reports if r.status == "modified")
    dry_run = sum(1 for r in reports if r.status == "dry_run")
    skipped = sum(1 for r in reports if r.status == "skipped")
    errors = sum(1 for r in reports if r.status == "error")
    cover_count = sum(1 for r in reports if r.cover_embedded)
    field_names_cn = {
        'title': '曲名', 'artist': '歌手', 'album': '专辑',
        'track_number': '曲目', 'disc_number': '碟片',
        'year': '年份', 'genre': '流派', 'composer': '作曲',
        'album_artist': '专辑艺人'
    }
    print("\n" + "=" * 70)
    print("  MP3 标签批量处理结果汇总")
    print("=" * 70)
    print(f"  总文件数:     {total}")
    print(f"  已修改:       {modified}")
    print(f"  试运行:       {dry_run}")
    print(f"  已跳过:       {skipped}")
    print(f"  处理错误:     {errors}")
    print(f"  封面嵌入:     {cover_count}")
    print("-" * 70)
    changed_reports = [r for r in reports if r.status in ("modified", "dry_run") or r.status == "error"]
    if changed_reports:
        print("\n  变更明细:")
        print("-" * 70)
        for r in changed_reports[:200]:
            status_icon = {"modified": "[✓]", "dry_run": "[~]", "skipped": "[ ]", "error": "[✗]", "pending": "[?]"}.get(r.status, "[?]")
            print(f"  {status_icon} {r.filepath}")
            for field, (old, new) in r.changes.items():
                fname = field_names_cn.get(field, field)
                print(f"      {fname}: {old or '(空)'}  →  {new}")
            if r.cover_embedded:
                print(f"      封面: 已嵌入")
            if r.error:
                print(f"      错误: {r.error}")
        if len(changed_reports) > 200:
            print(f"\n  ... 还有 {len(changed_reports) - 200} 条记录，请查看完整报告文件")
    print("\n" + "=" * 70)


def list_preset_rules():
    print("\n可用的预设解析规则:")
    print("-" * 60)
    for name, rule in PRESET_RULES.items():
        print(f"  规则名: {name}")
        print(f"  模式:   {rule['pattern']}")
        fields = ', '.join(f"{k}←{v}" for k, v in rule['fields'].items())
        print(f"  字段:   {fields}")
        print("-" * 60)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MP3标签批量处理工具 - 根据文件夹路径和文件名自动写入ID3标签",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  # 基本用法：扫描目录并使用自动解析模式
  python mp3_tagger.py "D:/Music"

  # 使用预设规则"歌手/专辑/曲号-曲名"
  python mp3_tagger.py "D:/Music" --rule artist_album_track

  # 自定义正则解析规则
  python mp3_tagger.py "D:/Music" --pattern "(?P<artist>[^/]+)/(?P<album>[^/]+)/(?P<track>\\d+)-(?P<title>.+)\\\\.mp3" --fields artist=artist album=album track_number=track title=title

  # 试运行（不写入文件）并生成HTML报告
  python mp3_tagger.py "D:/Music" --dry-run --report-html report.html

  # 嵌入封面图片，修复编码问题，覆盖已存在的标签
  python mp3_tagger.py "D:/Music" --embed-cover --fix-encoding --overwrite --overwrite-cover

  # 列出所有预设解析规则
  python mp3_tagger.py --list-rules
"""
    )
    parser.add_argument("directory", nargs="?", help="要扫描的音乐文件夹路径")
    parser.add_argument("-r", "--rule",
                        choices=list(PRESET_RULES.keys()),
                        help=f"使用预设解析规则 (可选: {', '.join(PRESET_RULES.keys())})")
    parser.add_argument("-p", "--pattern",
                        help="自定义正则表达式解析规则，使用命名捕获组")
    parser.add_argument("-f", "--fields", nargs="*", default=[],
                        help="自定义字段映射，格式: 目标字段=正则组名 (如: artist=art title=song)")
    parser.add_argument("--non-recursive", action="store_true",
                        help="不递归扫描子文件夹")
    parser.add_argument("--overwrite", action="store_true",
                        help="覆盖已存在且非空的标签（默认跳过）")
    parser.add_argument("--embed-cover", action="store_true",
                        help="查找并嵌入专辑封面图片")
    parser.add_argument("--overwrite-cover", action="store_true",
                        help="覆盖已存在的封面图片")
    parser.add_argument("--fix-encoding", action="store_true",
                        help="检查并修复GBK等编码乱码问题")
    parser.add_argument("--dry-run", action="store_true",
                        help="试运行模式，不写入任何文件")
    parser.add_argument("--default-artist", help="当无法解析时使用的默认歌手")
    parser.add_argument("--default-album", help="当无法解析时使用的默认专辑")
    parser.add_argument("--default-genre", help="当无法解析时使用的默认流派")
    parser.add_argument("--default-year", help="当无法解析时使用的默认年份")
    parser.add_argument("--report-html", metavar="FILE",
                        help="生成HTML格式的报告文件")
    parser.add_argument("--report-json", metavar="FILE",
                        help="生成JSON格式的报告文件")
    parser.add_argument("--list-rules", action="store_true",
                        help="列出所有预设的解析规则并退出")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="显示详细处理信息")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()
    if args.list_rules:
        list_preset_rules()
        return 0
    if not args.directory:
        parser.print_help()
        print("\n错误: 请指定要扫描的文件夹路径，或使用 --list-rules 查看预设规则")
        return 1
    if not os.path.isdir(args.directory):
        print(f"错误: 路径不存在或不是文件夹: {args.directory}")
        return 1
    if not MUTAGEN_AVAILABLE:
        print("警告: mutagen库未安装，脚本将无法写入标签。请运行: pip install mutagen")
    if args.fix_encoding and not CHARDET_AVAILABLE:
        print("提示: 可选库chardet未安装，编码检测将使用内置启发式方法。安装可提升检测精度: pip install chardet")
    print(f"扫描文件夹: {args.directory}")
    print(f"递归子目录: {'否' if args.non_recursive else '是'}")
    if args.rule:
        print(f"解析规则: {args.rule} (预设)")
    elif args.pattern:
        print(f"解析规则: 自定义正则")
        if args.fields:
            print(f"字段映射: {args.fields}")
    else:
        print(f"解析规则: 自动推断")
    print(f"覆盖已有标签: {'是' if args.overwrite else '否'}")
    print(f"嵌入封面图片: {'是' if args.embed_cover else '否'}")
    print(f"编码修复: {'是' if args.fix_encoding else '否'}")
    print(f"试运行模式: {'是' if args.dry_run else '否'}")
    print("-" * 60)
    mp3_files = scan_mp3_files(args.directory, not args.non_recursive)
    print(f"找到 {len(mp3_files)} 个MP3文件")
    if not mp3_files:
        print("未找到任何MP3文件，退出。")
        return 0
    reports: List[FileReport] = []
    cover_cache: Dict[str, Optional[str]] = {}
    for idx, fpath in enumerate(mp3_files, 1):
        if args.verbose or idx % 10 == 0 or idx == len(mp3_files):
            print(f"处理中 [{idx}/{len(mp3_files)}]: {os.path.basename(fpath)}")
        report = process_single_file(fpath, args, cover_cache)
        reports.append(report)
    print_console_report(reports)
    if args.report_html:
        generate_html_report(reports, args.report_html)
        print(f"\nHTML报告已保存到: {os.path.abspath(args.report_html)}")
    if args.report_json:
        generate_json_report(reports, args.report_json)
        print(f"JSON报告已保存到: {os.path.abspath(args.report_json)}")
    has_error = any(r.status == "error" for r in reports)
    return 1 if has_error else 0


if __name__ == "__main__":
    sys.exit(main())
