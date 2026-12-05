"""🤝 握手規則自我測試（壞了就不發）：用假的狀態檔跑 decide_with，確認第 6、7 版的規則算出來跟寫的一樣。
只用標準函式庫；跑法：python tools/hscheck.py"""
import os
import sys
import tempfile

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="hs_")          # 不碰真的 AppHandshake 資料夾
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import app_handshake as H  # noqa: E402

bad = []


def ok(cond, what):
    print(("  ✔ " if cond else "  ✘ ") + what)
    if not cond:
        bad.append(what)


pol = dict(H.POLICY_DEFAULT); pol["share"] = {}
IDLE, ACTIVE = 9999, 5
FS = lambda **k: {"app": "FusionStitch", "want": 2, "on": True, **k}
SC = lambda **k: {"app": "SortCut", "want": 2, "on": True, **k}

d = H.decide_with(FS(), [], pol, IDLE)
ok(d["mode"] == "alone" and d["cpu_cap"] is None, "只有自己在忙、沒人用電腦 → 全力跑")
d = H.decide_with(FS(), [SC()], pol, IDLE)
ok(d["mode"] == "split" and abs(d["cpu_cap"] - 50) < 0.1, "兩個都在忙、沒人用 → 50/50")
d = H.decide_with(FS(), [SC(ui_lag_ms=500)], pol, IDLE)
ok(d["cpu_cap"] is not None and d["cpu_cap"] <= 50, "第 6 版：對方畫面慢 500 ms → 不超過 60%（這裡 50 本來就比較低）")
d = H.decide_with(FS(), [SC(want=0, ui_lag_ms=1500)], pol, IDLE)
ok(d["cpu_cap"] == 40.0, "第 6 版：對方畫面卡 1.5 秒 → 這邊先讓到 40%")
d = H.decide_with(FS(), [SC(want=0, fg=True)], pol, ACTIVE)
ok(d["cpu_cap"] is not None and d["cpu_cap"] <= 100 - pol["reserve"] - pol["fg_reserve"] + 0.1, "第 6 版：你在用 SortCut → 多留 fg_reserve")
d = H.decide_with(FS(use={"hdd": ["D"]}), [SC(use={"hdd": ["D"]})], pol, IDLE)
d2 = H.decide_with(SC(use={"hdd": ["D"]}), [FS(use={"hdd": ["D"]})], pol, IDLE)
ok(d["hdd_wait"] == [] and d2["hdd_wait"] == ["D"], "第 7 版：一樣優先、同一顆 D: → 名字排前面的（FusionStitch）先，SortCut 等")
d = H.decide_with(FS(want=1, use={"hdd": ["D"]}), [SC(use={"hdd": ["D", "E"]})], pol, IDLE)
ok(d["hdd_wait"] == ["D"], "第 7 版：只是小複製（want 1）碰到對方在做重工作的 D: → 這邊等")
d = H.decide_with(FS(use={"hdd": ["D"]}), [SC(use={"hdd": ["E"]})], pol, IDLE)
ok(d["hdd_wait"] == [], "第 7 版：不同顆硬碟 → 不用等")
p2 = dict(pol, hdd_turns=False)
d2 = H.decide_with(SC(use={"hdd": ["D"]}), [FS(use={"hdd": ["D"]})], p2, IDLE)
ok(d2["hdd_wait"] == [], "第 7 版：hdd_turns 關掉 → 不等")
d = H.decide_with(FS(use={"hdd": ["D"]}), [SC(want=0, use={"hdd": ["D"]})], pol, IDLE)
ok(d["hdd_wait"] == [], "第 7 版：對方閒著（want 0）→ 不用等")

print("HSCHECK OK" if not bad else f"HSCHECK {len(bad)} 個規則不對")
sys.exit(1 if bad else 0)
