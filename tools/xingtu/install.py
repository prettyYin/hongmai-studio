"""Adapt a local ShotFlow 0.3.0 extension in place, keeping its ID and stored tasks."""
import argparse
import json
from datetime import datetime
from pathlib import Path
import re
import shutil


def replace_one(source: str, pattern: str, replacement: str) -> str:
    result, count = re.subn(pattern, lambda _: replacement, source, flags=re.MULTILINE)
    if count != 1:
        raise ValueError("扩展文件不匹配，未安装: " + pattern)
    return result


def install(folder: Path) -> None:
    folder = folder.resolve(strict=True)
    files = ("manifest.json", "worker.js", "popup.html", "popup.js", "xt-page.js")
    original = {file: (folder / file).read_text(encoding="utf-8-sig") for file in files}
    manifest = json.loads(original["manifest.json"])
    if manifest["name"] != "镜策 · 星图审核跟踪" or manifest["version"] != "0.3.0":
        raise ValueError("需要镜策 · 星图审核跟踪 0.3.0")
    changes = dict(original)
    entries = manifest["content_scripts"]
    bridge = {"matches": ["http://127.0.0.1:15173/*"], "js": ["hongmai.js"], "run_at": "document_idle"}
    if bridge not in entries:
        entries.append(bridge)
    manifest["version_name"] = "0.3.0 · 红擎"
    changes["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    changes["hongmai.js"] = Path(__file__).with_name("hongmai.js").read_text(encoding="utf-8-sig")

    # Only the top-level local precheck page can read. Support actions, registering
    # tasks and changing permissions remain exclusively in the extension popup.
    if "kind:'hongmai-location'" not in original["worker.js"]:
        worker = original["worker.js"]
        if "const hongmaiPanel=" in worker:
            worker = replace_one(
                worker, r"^ const hongmaiPanel=[^;]+;\n if\(!popup&&!\(\(panel\|\|hongmaiPanel\)&&m\.op==='snapshot'\)\)return;",
                " if(!popup&&!(panel&&m.op==='snapshot'))return;",
            )
        changes["worker.js"] = replace_one(
            worker, r"^ *if\(!popup&&!\(panel&&m\.op==='snapshot'\)\)return;",
            """ // SPA navigation may leave sender.url pointing at the initial document.
 // Ask only that same top-level isolated world to verify the live location.
 if(sender.frameId===0&&u.origin==='http://127.0.0.1:15173'&&!u.username&&!u.password&&
    sender.origin===u.origin&&sender.documentId&&Number.isInteger(sender.tab?.id)&&m.op==='snapshot'){
  chrome.tabs.sendMessage(sender.tab.id,{kind:'hongmai-location'},{documentId:sender.documentId})
   .then(x=>x?.precheck===true?thread(()=>handle({op:'snapshot'})):{ok:false})
   .then(respond,()=>respond({ok:false}));
  return true
 }
 if(!popup&&!(panel&&m.op==='snapshot'))return;""",
        )

    if 'id="show3263"' in original["popup.html"]:
        changes["popup.html"] = replace_one(
            original["popup.html"], r'<div class="bar"><span>反馈表</span>.*?id="show3263".*?</div>',
            '<button id="show" title="打开红擎预审修复">红擎 · 预审修复 ↗</button>',
        )
        changes["popup.js"] = replace_one(
            original["popup.js"], r"^act\(\$\('show'\),.*\nact\(\$\('show3263'\),.*$",
            "act($('show'),()=>chrome.tabs.create({url:'http://127.0.0.1:15173/clip-lab/precheck'}));",
        )
    changes["popup.html"] = changes["popup.html"].replace("修复需回到镜策确认", "修复请回到红擎确认")
    # Upgrade the label on an already adapted extension without touching its data.
    changes["popup.html"] = changes["popup.html"].replace("\u7ea2\u8109\u5de5\u574a", "红擎")
    if "(?:广告)?审核(?:未通过" in original["xt-page.js"]:
        changes["xt-page.js"] = replace_one(
            original["xt-page.js"], re.escape("(?:广告)?审核(?:未通过"),
            "(?:广告)?(?:审核|预审)(?:未通过",
        )

    changed = [f for f, body in changes.items()
               if not (folder / f).exists() or (folder / f).read_text(encoding="utf-8-sig") != body]
    if not changed:
        print("红擎已接入")
        return
    backup = folder.with_name(folder.name + ".before-hongmai-" + datetime.now().strftime("%Y%m%d%H%M%S%f"))
    backup.mkdir()
    for name in changed:
        if (folder / name).exists():
            shutil.copy2(folder / name, backup / name)
    try:
        for name in changed:
            (folder / name).write_text(changes[name], encoding="utf-8", newline="\n")
    except OSError:
        for name in changed:
            if (backup / name).exists():
                shutil.copy2(backup / name, folder / name)
            else:
                (folder / name).unlink(missing_ok=True)
        raise
    print("原文件已备份至", backup)
    print("请在原浏览器扩展管理页重新加载此扩展，并刷新预审修复和星图任务页。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="已加载扩展的原目录，包含 manifest.json")
    install(parser.parse_args().folder)
