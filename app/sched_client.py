"""🚦 效能調度（Dispatch）公版客戶端 v3 —— SortCut、ComfyRemote、FusionStitch 三套照抄這一個檔，不要各寫各的。
來源：TikLive（1060）。最新版永遠在中央的 /client.py（跟著 TikLive 更新），也在 TikLive 的公開倉庫 app/sched_client.py。
只用 Python 內建的東西（3.8 以上），沒有別的套件。檔案裡沒有任何網址、金鑰、帳號。

怎麼用（整套軟體只建一個）：
    D = Dispatch(app='SortCut', ver='V0.9.10', urls=[...], key='...', actions=我的動作清單函式)
    D.start()
    …要開始一個動作前：把它在清單裡報成 wait，然後
    if D.wait_go('ai_brain'):      # 中央點頭（或中央不在＝保底）才會回 True
        …做一小段…
        D.pace('ai_brain', 這一小段花了幾秒)   # 照中央給的份量歇一下
    D.btn()                        # 「🚦」按鈕要的東西：{'mode','tip','dot','url'}（公版畫面的網址，只能看）
    D.poke()                       # 動作的狀態剛變（開始、做完）：馬上回報一次，不用等 5 秒
    D.order(['dance', 'ai_brain']) # 手上有好幾種工作：照「效能調度」給的先後排（使用者在那邊把某個功能調高、按先做、按先停，這裡就會變）

規矩（跟規格書一樣，寫死在這裡，三套才會一模一樣）：
  ・每 5 秒回報一次（中央說 2 秒就 2 秒）；所有動作都列，沒在跑的報 idle。
  ・連續 20 秒連不到中央、或中央說調度關著 → mode() 不是 'central' → go() 一律 True、share() 回保底值。絕不卡死。
  ・這個檔不會改任何設定：金鑰只能回報和看。
"""
import hashlib, hmac, json, os, re, socket, subprocess, threading, time, urllib.error, urllib.request

SPEC = 3                                                                        # 公版第幾版（跟中央講的話、畫面、按鈕）
REV = 4                                                                         # 這個檔第幾次修（4：先停、繼續不用等總開關；forced()＝使用者按了繼續，自己和別的軟體的暫停都要解開；3：每個功能單獨控制——tier()、rank()、order()、held()、reason()；2：ctypes 型別只建一次、多張顯示卡時只認這三台的代號）
DEAD = 20.0                                                                     # 幾秒連不到中央就當它不在
MACHINES = {'DESKTOP-797CHJD': '1060', 'THE_TOWER_3060': '3060', 'LAPTOP-ACTDRP6N': '4080'}
COLORS = {'1060': '#22c55e', '3060': '#f97316', '4080': '#8b5cf6'}             # 共用規則 1：綠 1、橘 3、紫 4
BTN = {'icon': '🚦', 'size_px': 28, 'radius_px': 8, 'dot_px': 8,               # 公版按鈕：放在原本「等級／效能上限」的同一個位置
       'dot': {'central': '#22c55e', 'view': '#9ca3af', 'fallback': '#ef4444', 'off': '#6b7280'},
       'tip': {'central': '效能調度：調度中（照中央分的份量跑）', 'view': '效能調度：只看（照原本的方式跑）',
               'fallback': '效能調度：連不到中央（保底，照原本的方式跑）', 'off': '效能調度：還沒設定中央網址和金鑰'}}


def which_machine():
    """我是哪一台：先看顯示卡名稱（只認 1060／3060／4080；一台裝兩張卡、另一張是別的型號也不會認錯），看不出來再用電腦名稱；都不行回空字串（請讓使用者在設定選）."""
    try:
        o = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], capture_output=True, text=True, timeout=6,
                           creationflags=0x08000000 if os.name == 'nt' else 0).stdout
        for n in re.findall(r'(?:RTX|GTX)\s*(\d{4})', o or '', re.I):
            if n in COLORS: return n
    except Exception: pass
    return MACHINES.get(socket.gethostname().upper(), '')


_LII = []                                                                       # ctypes 的型別只建一次：每次呼叫都建，5 秒一次會一直多出收不掉的垃圾


def idle_seconds():
    """鍵盤滑鼠多久沒動（秒）；量不到回 None（那就不要送 idle_s）."""
    if os.name != 'nt': return None
    try:
        import ctypes
        if not _LII:
            class LII(ctypes.Structure): _fields_ = [('cbSize', ctypes.c_uint), ('dwTime', ctypes.c_uint)]
            _LII.append(LII)
        LII = _LII[0]; x = LII(); x.cbSize = ctypes.sizeof(LII)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(x)): return None
        return ((ctypes.windll.kernel32.GetTickCount() - x.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception: return None


def view_key(key):
    """只能看的金鑰（給公版畫面用）：從回報金鑰算出來，算不回去；只能讀狀態."""
    return hmac.new(str(key).encode(), b'sched-view', hashlib.sha256).hexdigest()[:40] if key else ''


class Dispatch:
    def __init__(self, app, ver, urls, key, actions, machine=None, sys_fn=None, idle_fn=idle_seconds, old_ui_removed=True):
        """app：'SortCut'／'ComfyRemote'／'FusionStitch'（定了不要改）。urls：中央網址，可以好幾個，照順序試。key：使用者從調度 App 複製來的金鑰。
        actions：函式，回這套「所有」動作的清單 [{'id','label','kind','state',…}]（格式見規格書 6.2）。sys_fn：回 {'cpu','ram','gpu','vram','disk'} 或 None。"""
        self.app = str(app); self.ver = str(ver); self.key = str(key or '').strip(); self.machine = str(machine or which_machine() or '')
        self.urls = [u.rstrip('/') for u in (urls or []) if re.fullmatch(r'https?://[\w.\-]{1,120}(:\d{1,5})?/?', str(u or '').strip())]
        self.actions = actions; self.sys_fn = sys_fn; self.idle_fn = idle_fn; self.ui = SPEC if old_ui_removed else 1
        self.r = None; self.ok_t = 0.0; self.url = ''; self.fails = 0; self.why = '' if self.ready() else '還沒設定中央網址和金鑰'
        self.safe = 80; self.peers = []; self.mine = {}; self._stop = False; self._th = None; self._lk = threading.Lock()
        self._ev = threading.Event(); self._last = 0.0; self.acked = {}                # acked：中央最近一次回答，是看到每個動作在什麼狀態時回的

    def configure(self, urls=None, key=None, machine=None):
        """使用者在設定頁改了網址或金鑰：不用重開，下一次回報就用新的."""
        with self._lk:
            if urls is not None: self.urls = [u.rstrip('/') for u in urls if re.fullmatch(r'https?://[\w.\-]{1,120}(:\d{1,5})?/?', str(u or '').strip())]; self.url = ''; self.fails = 0
            if key is not None: self.key = str(key or '').strip()
            if machine: self.machine = str(machine)
            self.r = None; self.ok_t = 0.0; self.why = '' if self.ready() else '還沒設定中央網址和金鑰'
        if self.ready(): self.start(); self.poke()
        return self

    # ---- 狀態 ----
    def ready(self): return bool(self.urls and re.fullmatch(r'[0-9a-f]{32,64}', self.key) and self.machine)

    def linked(self): return time.time() - self.ok_t < DEAD

    def mode(self):
        """'off' 沒設定／'fallback' 連不到中央／'view' 連著但調度關著（只看）／'central' 照中央的."""
        if not self.ready(): return 'off'
        if not self.linked(): return 'fallback'
        return 'central' if (self.r or {}).get('enabled') else 'view'

    def _a(self, aid): return ((self.r or {}).get('actions') or {}).get(aid) or {}

    def go(self, aid):
        """這個動作現在可不可以跑。不是照中央的時候一律 True（保底，絕不卡死）."""
        if self.held(aid): return False                                         # REV 4：先停不用等總開關
        return True if self.mode() != 'central' else bool(self._a(aid).get('go', True))

    def unload(self, aid): return self.mode() == 'central' and bool(self._a(aid).get('unload'))

    # ---- 每個功能單獨控制（REV 3）：使用者只在「效能調度」調，這裡只是把它說的話拿出來用 ----
    def tier(self, aid):
        """這個功能的順位：3 高／2 中／1 低（中央沒在管 → 2）."""
        try: return max(1, min(3, int(self._a(aid).get('tier') or 2))) if self.mode() == 'central' else 2
        except Exception: return 2

    def rank(self, aid):
        """這個功能在「這套軟體自己的功能」裡排第幾（1＝最先做；中央沒在管 → 99）."""
        try: return int(self._a(aid).get('rank') or 99) if self.mode() == 'central' else 99
        except Exception: return 99

    def held(self, aid):
        """使用者在效能調度按了「先停這個」（這時 go() 也會是 False）."""
        return self.ready() and self.linked() and bool(self._a(aid).get('hold'))

    def forced(self, aid):
        """REV 4 使用者在效能調度按了「繼續」：回那一次的編號（按的時間），沒按過回 0。不是 0 → 自己以前的暫停、別的軟體叫你停的，通通解開、不要再擋；
        編號變大＝又按了一次。保護用的（硬碟滿了、過熱、1060 錄影）不算暫停，照舊."""
        try: return int(self._a(aid).get('force') or 0) if self.ready() and self.linked() and not self.held(aid) else 0
        except Exception: return 0

    def reason(self, aid):
        """這個功能現在不能跑的原因（給畫面上那一行字用；沒有原因回空字串）."""
        if self.held(aid): return '在效能調度按了「先停」'
        return str(self._a(aid).get('why') or '')[:40] if self.mode() == 'central' else ''

    def order(self, ids):
        """手上有好幾種工作要做：照效能調度給的先後排好再回來（中央沒在管 → 原本的順序）。先做排最前面的那一種；每做完一小段再排一次."""
        ids = list(ids)
        return ids if self.mode() != 'central' else sorted(ids, key=lambda i: (self.rank(i), ids.index(i)))

    def share(self, aid):
        """這個動作可以用那台顯示卡幾 %。保底時＝safe_cap ÷（同一台有接上的軟體數）；自己另有舊的保底做法（budget.json）的照舊的，不用這個數."""
        if self.mode() == 'central': return max(0, min(100, int(self._a(aid).get('share', 100))))
        return max(5, int(self.safe / (len(self.peers) + 1)))

    def cpu_share(self):
        if self.mode() == 'central': return max(1, min(100, int((self.r or {}).get('cpu_share', 100))))
        return max(5, int(self.safe / (len(self.peers) + 1)))

    def wait_go(self, aid, timeout=None, poll=0.2, cancel=None):
        """等中央點頭。回 True＝可以跑（含保底）；False＝被取消或等太久。
        呼叫前要先讓 actions() 把這個動作報成 wait：中央要「看過它在等」之後回的 go 才算數（不然拿到的是它還閒著時的答案）。
        15 秒內中央都沒看到它在等（多半是 actions() 沒報成 wait）→ 當作沒接好，放行，不卡死."""
        t0 = time.time(); self.poke()
        while True:
            if self.held(aid):                                                  # REV 4：被先停 → 一直等到放行（可以取消、逾時）
                if (cancel and cancel()) or (timeout is not None and time.time() - t0 > timeout): return False
                time.sleep(poll); continue
            if self.mode() != 'central': return True
            seen = self.acked.get(aid) in ('wait', 'run')
            if seen and self._a(aid).get('go', True): return True
            if not seen and time.time() - t0 > 15: self.why = f'{aid} 沒有報成 wait，先放行'; return True
            if (cancel and cancel()) or (timeout is not None and time.time() - t0 > timeout): return False
            time.sleep(poll)

    def pace(self, aid, worked_s, max_sleep=5.0):
        """跑一段、歇一段：剛做了 worked_s 秒，照份量歇一下（share 100 就不歇）。回歇了幾秒."""
        sh = self.share(aid)
        if sh >= 100 or worked_s <= 0: return 0.0
        z = min(max_sleep, worked_s * (100 - sh) / max(1, sh)); time.sleep(z); return z

    def view_url(self, compact=False):
        """「🚦」按鈕開的網址：中央的公版畫面（只能看）。# 後面那段不會送到伺服器。這個網址不要寫進任何檔案或紀錄."""
        u = self.url or (self.urls[0] if self.urls else '')
        return f"{u}/view{'?griddeck=1' if compact else ''}#v={view_key(self.key)}" if u and self.key else ''

    def btn(self, compact=False):
        """「🚦」按鈕要的全部（網頁版：自己開一個只讀的路由，直接回這個；url 當場算，不要存）."""
        m = self.mode()
        return {'mode': m, 'tip': self.status_text(), 'dot': BTN['dot'][m], 'url': self.view_url(compact), 'icon': BTN['icon']}

    def status_text(self):
        """按鈕旁邊（或滑過去）的那一行字：三套一模一樣."""
        m = self.mode(); t = BTN['tip'][m]
        if m == 'central' and (self.r or {}).get('boost'): t += f"；⚡ 絕對優先：{self.r['boost'].get('app')}"
        return t if m != 'fallback' or not self.why else f'{t}（{self.why}）'

    # ---- 回報 ----
    def report(self):
        acts = []
        for a in list(self.actions() or [])[:32]:
            if isinstance(a, dict) and a.get('id'): acts.append(a)
        self.mine = {str(a['id']): a.get('state', 'idle') for a in acts}
        d = {'v': 2, 'from': self.machine, 'app': self.app, 'ver': self.ver, 'actions': acts, 'obey': self.mode() == 'central', 'ui': self.ui, 'rev': REV}
        try:
            i = self.idle_fn() if self.idle_fn else None
            if i is not None: d['idle_s'] = round(i)
        except Exception: pass
        try:
            s = self.sys_fn() if self.sys_fn else None
            if isinstance(s, dict): d['sys'] = s
        except Exception: pass
        return d

    def _post(self, url, obj, timeout=4):
        rq = urllib.request.Request(url + '/api/sched/report', data=json.dumps(obj).encode('utf-8'),
                                    headers={'Content-Type': 'application/json', 'X-Sched-Key': self.key, 'User-Agent': self.app})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(rq, timeout=timeout) as r: return json.loads(r.read(200000).decode('utf-8'))

    def poke(self):
        """動作的狀態剛變（要開始、做完了）：叫背景線馬上回報一次，中央才會立刻重算（不然要等到下一個 5 秒）。最快半秒一次."""
        self._ev.set()

    def step(self):
        """回報一次；回下次幾秒後再報。平常由 start() 的背景線自己叫."""
        if not self.ready(): return 30
        self._last = time.time(); rep = self.report(); us = list(self.urls)
        if self.url in us: us = [self.url] if self.fails < 3 else [self.url] + [u for u in us if u != self.url]
        for u in us:
            try:
                r = self._post(u, rep)
                if isinstance(r, dict) and r.get('ok'):
                    with self._lk:
                        self.r = r; self.ok_t = time.time(); self.url = u; self.fails = 0; self.why = ''
                        self.acked = {str(a['id']): a.get('state', 'idle') for a in rep['actions']}
                        if r.get('safe_cap') is not None: self.safe = max(5, min(100, int(r['safe_cap'])))
                        self.peers = [str(x) for x in (r.get('peers') or [])][:8]
                    return max(2, min(30, float(r.get('next_s') or 5)))
                self.why = str((r or {}).get('message') or '中央不收')[:80]
            except urllib.error.HTTPError as ex:
                self.why = {401: '金鑰不對（到調度 App 最下面「🔑」重新複製）', 429: '回報太頻繁，中央先不理'}.get(ex.code, f'中央回 {ex.code}')
            except Exception as ex: self.why = f'連不到中央（{type(ex).__name__}）'
        self.fails += 1
        return 5 if self.fails < 6 else 30

    def _loop(self):
        time.sleep(1)
        while not self._stop:
            self._ev.clear()                                                    # 先清再報：回報途中有人 poke，報完會馬上再報一次
            try: nx = self.step()
            except Exception as ex: self.why = f'{type(ex).__name__}'; nx = 10
            t = time.time() + nx
            while not self._stop and time.time() < t:
                if self._ev.wait(0.25):                                         # 有人 poke：馬上報（跟上一次至少隔半秒，不會狂打中央）
                    if time.time() - self._last >= 0.5: break
                    time.sleep(0.1)

    def start(self):
        if self._th is None and self.ready():
            self._th = threading.Thread(target=self._loop, name='Dispatch', daemon=True); self._th.start()
        return self

    def stop(self): self._stop = True; self._ev.set()

    def ping(self, url, timeout=4):
        """設定畫面的「測試」按鈕：這個網址通不通（不用金鑰）."""
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url.rstrip('/') + '/api/sched/ping', timeout=timeout) as r:
                j = json.loads(r.read(20000).decode('utf-8')); return bool(j.get('ok') and j.get('app') == 'Dispatch')
        except Exception: return False
