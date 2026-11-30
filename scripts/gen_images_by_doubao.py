#!/usr/bin/env python3
"""用连接在 Mac 上的 Android 手机「豆包」App 批量生成文章配图。

流程（已实测打通）：
  唤醒解锁 → 启动豆包 → 新对话 → AdbIME 注入中文提示词 → 发送 →
  轮询等出图 → 点保存入相册 → adb pull → 尺寸校验 → 落盘目标目录

用法示例：
  python3 scripts/gen_images_by_doubao.py \
      --date-from 2026-12-01 --date-to 2026-12-05 \
      --posts-dir .bfbt/runs/20261129-155210-deliver/results/posts \
      --out-root "/Volumes/T7/宣传/发帖/2026-11-29-12月内容包/images" \
      --log-file .bfbt/runs/20261129-165624-images/results/image-log.md

特性：--date-from/--date-to/--version 区间选择；目标文件已存在则跳过（断点续跑）；
     单张失败自动重试 2 次；两台手机并发（共享任务队列）。
"""
import argparse
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime

ADB_BIN = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")
PKG = "com.larus.nova"
ACTIVITY = "com.larus.nova/com.larus.home.impl.alias.AliasActivity1"
IME = "com.android.adbkeyboard/.AdbIME"
LOCK_PASSWORD = "615243"
PROMPT_SUFFIX = "。只生成一张图，竖版3:4，画面文字保持清晰简洁。"
GEN_TIMEOUT = 150          # 等待豆包出图最长秒数
SAVE_TIMEOUT = 40          # 等待相册落文件最长秒数
RATIO_LO, RATIO_HI = 0.68, 0.82   # 竖版 3:4 允许区间

META_LOCK = threading.Lock()


def log(msg):
    with META_LOCK:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def adb(serial, *args, timeout=30, binary=False):
    cmd = [ADB_BIN, "-s", serial, "shell"] + list(args)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if binary:
        return r.stdout
    return r.stdout.decode("utf-8", errors="ignore")


def adb_host(serial, *args, timeout=30):
    """adb 在宿主机侧的子命令（不进设备 shell）"""
    cmd = [ADB_BIN, "-s", serial] + list(args)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", errors="ignore")


# ---------- UI dump ----------

def dump_ui(serial, attempts=5):
    """uiautomator dump，每次先删旧文件保证读到的是新 dump。

    豆包新对话页有轮播动画，uiautomator 可能报 "could not get idle state"
    （此时 stderr 有 ERROR 且不生成文件），必须重试；旧文件残留会让我们
    读到几分钟前的 stale UI——这是此前注入校验误判的根因。
    """
    for i in range(attempts):
        adb(serial, "rm", "-f", "/sdcard/ui.xml", timeout=10)
        try:
            adb(serial, "uiautomator", "dump", "/sdcard/ui.xml", timeout=15)
            xml = adb(serial, "cat", "/sdcard/ui.xml", timeout=15)
            if "<node" in xml:
                return xml
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    return ""


def find_center(xml, *, rid=None, desc=None, contains_any=None):
    """按 resource-id / content-desc 匹配节点，返回中心坐标。contains_any 任一子串命中即可。"""
    pat = re.compile(r"<node[^>]*>")
    for node in pat.findall(xml):
        r = re.search(r'resource-id="([^"]*)"', node)
        d = re.search(r'content-desc="([^"]*)"', node)
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
        r = r.group(1) if r else ""
        d = d.group(1) if d else ""
        ok = True
        if rid is not None and not r.endswith(rid):
            ok = False
        if desc is not None and d != desc:
            ok = False
        if contains_any is not None and not any(c in r or c in d for c in contains_any):
            ok = False
        if ok and b:
            x1, y1, x2, y2 = map(int, b.groups())
            return (x1 + x2) // 2, (y1 + y2) // 2
    return None


def node_attr(xml, rid, attr="text"):
    for node in re.findall(r"<node[^>]*>", xml):
        r = re.search(r'resource-id="([^"]*)"', node)
        if r and r.group(1).endswith(rid):
            m = re.search(rf'{attr}="([^"]*)"', node)
            if m:
                return m.group(1)
    return ""


# ---------- 设备准备 ----------

def ensure_awake_unlocked(serial):
    xml_win = adb(serial, "dumpsys", "window")
    if "mCurrentFocus" in xml_win and (
        "Keyguard" in xml_win or "AOD" in xml_win or "NotificationShade" in xml_win
    ) and "launcher" not in xml_win and PKG not in xml_win:
        log(f"{serial}: 屏幕锁定，尝试解锁")
        adb(serial, "input", "keyevent", "224")
        time.sleep(1)
        size = adb(serial, "wm", "size")
        m = re.search(r"(\d+)x(\d+)", size)
        w, h = (int(m.group(1)), int(m.group(2))) if m else (1080, 2400)
        adb(serial, "input", "swipe", str(w // 2), str(int(h * 0.85)), str(w // 2), str(int(h * 0.15)), "200")
        time.sleep(1.2)
        adb(serial, "input", "text", LOCK_PASSWORD)
        time.sleep(0.8)
        adb(serial, "input", "keyevent", "66")
        time.sleep(2)
        focus = adb(serial, "dumpsys", "window")
        if "Keyguard" in focus or "AOD" in focus:
            raise RuntimeError("解锁失败，请人工检查")


def ensure_ime(serial):
    """确保 AdbIME 生效。

    Android 16 上 AdbIME 的动态 receiver 可能因进程状态失效（广播收不到），
    实测 force-stop 后重设输入法可恢复，因此每张图前完整重置一次。
    """
    pkgs = adb(serial, "pm", "list", "packages")
    if "com.android.adbkeyboard" not in pkgs:
        raise RuntimeError("未安装 AdbKeyboard，无法中文输入")
    ime_list = adb(serial, "ime", "list", "-s")
    other_ime = next((ln.strip() for ln in ime_list.splitlines()
                      if ln.strip() and "adbkeyboard" not in ln), None)
    adb(serial, "am", "force-stop", "com.android.adbkeyboard")
    time.sleep(0.8)
    if other_ime:
        adb(serial, "ime", "set", other_ime)
        time.sleep(0.8)
    adb(serial, "ime", "enable", IME)
    adb(serial, "ime", "set", IME)
    time.sleep(1.5)


# ---------- 豆包流程 ----------

def screen_size(serial):
    m = re.search(r"(\d+)x(\d+)", adb(serial, "wm", "size"))
    return (int(m.group(1)), int(m.group(2))) if m else (1200, 2664)


def open_new_chat(serial):
    """进入新对话页。am start 后落在的页面（对话页/首页）是静态的，dump 可用；
    新对话页有轮播动画 dump 不可用，因此只在 am start 后 dump 一次。"""
    w, h = screen_size(serial)
    adb(serial, "am", "start", "-n", ACTIVITY)
    time.sleep(4)
    xml = dump_ui(serial)
    btn = find_center(xml, contains_any=["larus_chat_top_left_create_new"]) if xml else None
    if btn:
        adb(serial, "input", "tap", str(btn[0]), str(btn[1]))
        time.sleep(2.5)
    elif xml and not find_center(xml, rid="input_text"):
        raise RuntimeError("既找不到新对话按钮，也找不到输入框")
    # 无论是否点过按钮，统一盲点底部输入框区域确认聚焦（新对话页/首页布局一致）
    adb(serial, "input", "tap", str(w // 2), str(int(h * 0.9535)))


def clean_prompt(text):
    # ADBKeyboard/设备 shell 会被半角引号、$、反引号、反斜杠干扰；生图提示词统一改为安全字符
    text = text.replace("`", "").replace("$", "").replace("\\", "")
    for ch in ['"', "'", "\u201c", "\u201d", "\u2018", "\u2019"]:
        text = text.replace(ch, "")
    text = text.replace("(", "（").replace(")", "）")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def type_prompt(serial, text):
    """注入提示词并发送。

    新对话页轮播动画导致 uiautomator dump 不可用，无法用 text 属性校验注入，
    实测广播注入是成功的（截屏可见），因此：盲点聚焦 → 清空 → 注入 → 收键盘
    → 盲点发送按钮。真正的校验由 send_and_wait_image 的出图轮询承担。
    """
    w, h = screen_size(serial)
    input_y = int(h * 0.9535)
    send_x, send_y = int(w * 0.9), int(h * 0.9535)
    adb(serial, "input", "tap", str(w // 2), str(input_y))
    time.sleep(1.5)
    adb(serial, "am", "broadcast", "-a", "ADB_CLEAR_TEXT")
    time.sleep(1)
    # adb shell 会把参数重新拼给设备 shell，含空格文本必须整体加引号
    subprocess.run([ADB_BIN, "-s", serial, "shell", "am broadcast -a ADB_INPUT_TEXT --es msg \"%s\"" % text],
                   capture_output=True, timeout=15)
    time.sleep(2.5)
    # 收键盘：发送按钮位置固定在右下角，避免键盘布局偏移
    adb(serial, "input", "keyevent", "111")
    time.sleep(1.5)
    adb(serial, "input", "tap", str(send_x), str(send_y))
    time.sleep(3)


def send_and_wait_image(serial):
    """发送已由 type_prompt 完成，这里轮询等出图。

    生成中页面有进度动画 dump 多半失败（返回空继续等），出图后页面静态化，
    dump 恢复、找到 image_download 保存按钮。
    """
    deadline = time.time() + GEN_TIMEOUT
    while time.time() < deadline:
        time.sleep(6)
        xml = dump_ui(serial)
        img = find_center(xml, rid="image_download")
        if img:
            return img
    raise RuntimeError(f"等待 {GEN_TIMEOUT}s 未出图")


def save_and_pull(serial, tmp_path):
    xml = dump_ui(serial)
    save_btn = find_center(xml, rid="image_download", desc="保存")
    if not save_btn:
        raise RuntimeError("保存按钮不存在")
    today = datetime.now().strftime("%Y-%m-%d")
    # 快照保存前已存在的今日文件：之后只接受新出现的文件，否则相册旧图会被当成本次结果抓走
    # （阶段 B 实测根因：12-06 V2 抓到早前样张、12-08 V2 抓到上一任务遗留）
    existing = set()
    for line in adb(serial, "ls", "-l", "/sdcard/Pictures/", timeout=15).splitlines():
        m = re.match(r"[-rwx]+\S*\s+\S+\s+\S+\s+\S+\s+(\d+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d)\s+(\S+\.png)$", line.strip())
        if m and m.group(2).startswith(today):
            existing.add(m.group(3))
    adb(serial, "input", "tap", str(save_btn[0]), str(save_btn[1]))
    # 等待相册新文件（豆包存为 /sdcard/Pictures/<毫秒时间戳>.png）
    deadline = time.time() + SAVE_TIMEOUT
    remote = None
    while time.time() < deadline:
        time.sleep(3)
        listing = adb(serial, "ls", "-l", "/sdcard/Pictures/", timeout=15)
        newest = None
        for line in listing.splitlines():
            m = re.match(r"[-rwx]+\S*\s+\S+\s+\S+\s+\S+\s+(\d+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d)\s+(\S+\.png)$", line.strip())
            if not m:
                continue
            size, mtime, name = m.group(1), m.group(2), m.group(3)
            if mtime.startswith(today) and int(size) > 100_000:
                newest = (name, size)
        if newest and newest[0] not in existing:
            remote = "/sdcard/Pictures/" + newest[0]
            break
    if not remote:
        raise RuntimeError("相册未出现新文件")
    # 文件写盘稳定后再 pull
    last = -1
    for _ in range(4):
        time.sleep(1.5)
        cur = adb(serial, "stat", "-c", "%s", remote, timeout=10).strip()
        if cur.isdigit() and int(cur) == last and int(cur) > 100_000:
            break
        last = int(cur) if cur.isdigit() else last
    adb_host(serial, "pull", remote, tmp_path, timeout=60)
    return remote


def check_png(path):
    size = os.path.getsize(path)
    if size < 100_000:
        return False, f"文件过小 {size}B"
    with open(path, "rb") as f:
        head = f.read(24)
    if not head.startswith(b"\x89PNG"):
        return False, "不是PNG"
    w, h = struct.unpack(">II", head[16:24])
    if w >= h:
        return False, f"非竖版 {w}x{h}"
    ratio = w / h
    if not (RATIO_LO <= ratio <= RATIO_HI):
        return False, f"比例异常 {w}x{h} ratio={ratio:.3f}"
    return True, f"{w}x{h}"


# ---------- 提示词解析 ----------

def parse_posts(posts_dir, date_from, date_to, versions):
    """返回 {date: {V1: prompt, ...}}，仅取指定日期与版本"""
    dates = []
    d0 = datetime.strptime(date_from, "%Y-%m-%d")
    d1 = datetime.strptime(date_to, "%Y-%m-%d")
    cur = d0
    while cur <= d1:
        dates.append(cur.strftime("%Y-%m-%d"))
        cur = datetime.fromtimestamp(cur.timestamp() + 86400)
    tasks = {}
    for ds in dates:
        path = os.path.join(posts_dir, f"{ds}.md")
        if not os.path.exists(path):
            log(f"警告：缺文案 {path}")
            continue
        content = open(path, encoding="utf-8").read()
        sections = re.split(r"^## ", content, flags=re.M)[1:]
        for sec in sections:
            vm = re.match(r"(V\d)", sec)
            if not vm:
                continue
            ver = vm.group(1)
            if versions and ver not in versions:
                continue
            pm = re.search(r"\*\*配图提示词（豆包）\*\*[：:]\s*(.+)", sec)
            if not pm:
                log(f"警告：{ds} {ver} 未找到配图提示词")
                continue
            tasks.setdefault(ds, {})[ver] = pm.group(1).strip()
    return tasks


# ---------- 主流程 ----------

def build_task_list(prompts, out_root):
    tasks = []
    for ds in sorted(prompts):
        for ver in sorted(prompts[ds]):
            prompt = prompts[ds][ver]
            # 目录约定 images/2026-12-DD
            target = os.path.join(out_root, ds, f"{ver}.png")
            tasks.append({"date": ds, "ver": ver, "prompt": prompt, "target": target})
    return tasks


def run_one(serial, task, tmp_dir):
    ds, ver = task["date"], task["ver"]
    full_prompt = clean_prompt(task["prompt"]) + PROMPT_SUFFIX
    tmp_path = os.path.join(tmp_dir, f"{ds}_{ver}_{serial}.png")
    ensure_awake_unlocked(serial)
    ensure_ime(serial)
    open_new_chat(serial)
    type_prompt(serial, full_prompt)
    log(f"{serial} {ds} {ver}: 已注入并发送，等待出图")
    send_and_wait_image(serial)
    log(f"{serial} {ds} {ver}: 已出图，保存中")
    remote = save_and_pull(serial, tmp_path)
    ok, info = check_png(tmp_path)
    if not ok:
        os.remove(tmp_path)
        raise RuntimeError(f"校验失败：{info}")
    os.makedirs(os.path.dirname(task["target"]), exist_ok=True)
    shutil.copyfile(tmp_path, task["target"])
    os.remove(tmp_path)
    # 清掉相册里的临时文件，避免下次误取
    adb(serial, "rm", "-f", remote, timeout=10)
    return info


def worker(serial, q, results, tmp_dir, samples_dir):
    while True:
        try:
            task = q.get_nowait()
        except queue.Empty:
            return
        ds, ver = task["date"], task["ver"]
        tag = f"{ds}/{ver}"
        target = task["target"]
        if os.path.exists(target) and os.path.getsize(target) > 100_000:
            log(f"{serial} {tag}: 目标已存在，跳过（断点续跑）")
            with META_LOCK:
                results.append({"date": ds, "ver": ver, "serial": serial, "model": None,
                                "status": "skipped", "info": "已存在", "target": target})
            q.task_done()
            continue
        err = None
        info = ""
        for attempt in range(3):  # 首次 + 重试2次
            try:
                info = run_one(serial, task, tmp_dir)
                err = None
                break
            except Exception as e:
                err = f"attempt{attempt + 1}: {e}"
                log(f"{serial} {tag}: {err}")
                time.sleep(3)
        if err is None:
            log(f"{serial} {tag}: 完成 {info}")
            with META_LOCK:
                results.append({"date": ds, "ver": ver, "serial": serial, "model": None,
                                "status": "ok", "info": info, "target": target})
            if samples_dir and len(samples_dir) > 0:
                os.makedirs(samples_dir, exist_ok=True)
                shutil.copyfile(target, os.path.join(samples_dir, f"sample-{ds}-{ver}.png"))
        else:
            with META_LOCK:
                results.append({"date": ds, "ver": ver, "serial": serial, "model": None,
                                "status": "failed", "info": err, "target": target})
        q.task_done()


def device_label(serial):
    model = adb(serial, "getprop", "ro.product.model").strip()
    ver = adb(serial, "getprop", "ro.build.version.release").strip()
    return f"{model}(Android {ver})"


def write_image_log(results, path):
    lines = ["# 配图生成日志（手机豆包）\n",
             f"更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n",
             "| 日期 | 版本 | 设备 | 状态 | 尺寸/备注 | 目标文件 |", "|---|---|---|---|---|---|"]
    with META_LOCK:
        for r in results:
            lines.append(f"| {r['date']} | {r['ver']} | {r['serial']} | {r['status']} | {r['info']} | {r['target']} |")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_index(prompts, out_root, results):
    """每天目录写 images-index.md：版本→提示词→设备"""
    serial_model = {}
    with META_LOCK:
        for r in results:
            serial_model[r["serial"]] = serial_model.get(r["serial"], r["serial"])
    for ds, vers in prompts.items():
        idx = [f"# {ds} 配图索引\n", "生成方式：手机豆包 App 文生图（PNG，竖版3:4）\n"]
        for ver in sorted(vers):
            used = next((r["serial"] for r in results if r["date"] == ds and r["ver"] == ver), "unknown")
            model = serial_model.get(used, used)
            idx.append(f"\n## {ver}.png\n")
            idx.append(f"- 生成手机：{used} {model}\n")
            idx.append(f"- 配图提示词：{vers[ver]}\n")
        path = os.path.join(out_root, ds, "images-index.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(idx) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date-from", required=True)
    ap.add_argument("--date-to", required=True)
    ap.add_argument("--version", default="V1,V2,V3", help="逗号分隔，如 V1,V2,V3")
    ap.add_argument("--posts-dir", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--serials", default="auto", help="auto 或逗号分隔的 adb serial")
    ap.add_argument("--log-file", default=None, help="results/image-log.md 路径")
    ap.add_argument("--samples-dir", default="", help="样张副本目录")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    versions = [v.strip().upper() for v in args.version.split(",") if v.strip()]
    prompts = parse_posts(args.posts_dir, args.date_from, args.date_to, versions)
    if not prompts:
        print("没有可执行任务", file=sys.stderr)
        sys.exit(1)

    if args.serials == "auto":
        out = subprocess.run([ADB_BIN, "devices"], capture_output=True, text=True).stdout
        serials = [ln.split("\t")[0] for ln in out.splitlines() if "\tdevice" in ln]
    else:
        serials = [s.strip() for s in args.serials.split(",") if s.strip()]
    if not serials:
        print("没有可用设备", file=sys.stderr)
        sys.exit(1)

    tasks = build_task_list(prompts, args.out_root)
    total = len(tasks)
    print(f"任务 {total} 张：{[(t['date'], t['ver']) for t in tasks]}")
    print(f"设备 {serials}")
    for s in serials:
        print(f"  {s}: {device_label(s)}")
    if args.dry_run:
        for t in tasks:
            skip = os.path.exists(t["target"]) and os.path.getsize(t["target"]) > 100_000
            print(f"  {t['date']} {t['ver']} -> {t['target']} {'(跳过)' if skip else ''}")
        return

    tmp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".tmp_doubao_pull")
    os.makedirs(tmp_dir, exist_ok=True)
    q = queue.Queue()
    for t in tasks:
        q.put(t)
    results = []
    threads = [threading.Thread(target=worker, args=(s, q, results, tmp_dir, args.samples_dir), daemon=True)
               for s in serials]
    for t in threads:
        t.start()
    for t in threads:
        t.join(7200)

    if args.log_file:
        os.makedirs(os.path.dirname(args.log_file), exist_ok=True)
        write_image_log(results, args.log_file)
    write_index(prompts, args.out_root, results)

    ok = sum(1 for r in results if r["status"] == "ok")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    failed = [r for r in results if r["status"] == "failed"]
    print(f"\n完成 {ok}，跳过 {skipped}，失败 {len(failed)}")
    for r in failed:
        print(f"  失败 {r['date']}/{r['ver']}: {r['info']}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
