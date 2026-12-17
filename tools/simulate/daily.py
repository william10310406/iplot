"""每天一批模擬資料：很多新人物、每人兩段（先寫模組、再做今天的事），用到當天預算為止，附把關報告（D195）。

    SIM_ANTHROPIC_API_KEY=... python3 tools/simulate/daily.py --root /mnt/project-files/sim
    python3 tools/simulate/daily.py --root ... --dry-run          # 只看今天能花多少

一輪一輪做，直到今天的錢快用完（或時間到）：
1. 人物不讓模型自由發揮：程式從屬性格子抽（grid.py，每個屬性的值一天裡輪流排滿），Haiku 照屬性寫成具體的人；
   描述跟已有的人太像就丟掉（字的雙字組 Jaccard）。存進 personas-all.json，每人帶 attrs。
2. 頭幾天以人物為單位挑 300 人當「沒見過的人」考卷：紀錄寫到 daily-heldout/日期/，名單在 holdout-personas.json，
   永遠不進訓練。
3. 每個新人物跑 2 段（sim.py --keep-home：同一個資料夾接著用；--seed：每段的狀況與意外照屬性抽，variety.py），
   偶爾一輪用 Sonnet。
   run 編號避開考卷來源（eval-source-runs.json）。
4. 跑完比操作軌跡（audit.py）：同一個操作模式已經收夠的，那一段放 daily-dropped/日期/，不進訓練。
5. 每輪抽 2 段請 Sonnet 看（不是生人的那個模型，一天約 20 段）：判不合理的那段放 daily-dropped/；
   不合理超過三成就停下當天的批次。收尾寫 report.md（格子覆蓋、軌跡相似度、模式數、去重、抽查、隨機 10 人）
   和 day.json。花費每輪記進帳本 spend.json；整月（含保留給審查機器人的）到上限就不跑。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from audit import read_jsonl  # noqa: E402

SONNET_WAVE = 6  # Sonnet 貴 20 倍，一輪只生、只跑這麼多人
MIN_AUDITS = 6  # 抽查到這麼多段以上，才用不合理的比例決定要不要停
WRITER, AUDITOR = "claude-haiku-5-5", "claude-sonnet-5-5"  # 生人物與大多數大腦用便宜的，抽查與少數大腦用另一個
TOKENS = ("input", "output", "cache_read", "cache_write")
PRICE = {WRITER: (0.10, 0.50, 0.01, 0.125), AUDITOR: (2.0, 10.0, 0.10, 2.5)}  # 每百萬 token：輸入、輸出、讀快取、寫快取


def cost(usage: dict | None) -> float:
    if not usage or usage.get("model") == "random" or not any(usage.get(k) for k in TOKENS):
        return 0.0
    if usage.get("model") is None:  # 有用 token 卻沒說哪個模型：不猜價錢
        raise ValueError(f"usage 沒有 model，算不出價錢：{usage}")
    p = PRICE.get(str(usage["model"]))
    if p is None:  # 不認得的模型不猜價錢：猜便宜了帳本擋不住月上限
        raise ValueError(f"PRICE 沒有 {usage['model']} 的價錢，先加進 daily.py 的 PRICE")
    return (usage.get("input", 0) * p[0] + usage.get("output", 0) * p[1] + usage.get("cache_read", 0) * p[2]
            + usage.get("cache_write", 0) * p[3]) / 1e6


def month_spent(ledger: dict, month: str) -> float:
    m = ledger.get(month) or {}
    return float(m.get("before", 0)) + float(m.get("reserve", 0)) + sum(m.get("days", {}).values())


def api_refused(e: Exception) -> bool:
    """Claude API 回 4xx（帳戶額度到了、金鑰被停、請求不對）：再叫也一樣，收工出報告。
    用類別所在的模組認，不 import anthropic：跑測試的環境不一定裝了它。限流（429）與 5xx 照舊往外丟。"""
    code = getattr(e, "status_code", None)
    return type(e).__module__.startswith("anthropic") and isinstance(code, int) and 400 <= code < 500 and code != 429


def client_with_meter():
    """這個程序裡的 Claude 呼叫（寫人物、抽查）都算進 meter.usd。"""
    from gen_personas import make_client  # noqa: PLC0415

    client = make_client()
    real = client.messages.create
    meter = {"usd": 0.0}

    def create(*a, **kw):
        r = real(*a, **kw)
        u = r.usage
        meter["usd"] += cost({"model": kw.get("model", ""), "input": u.input_tokens, "output": u.output_tokens,
                              "cache_read": u.cache_read_input_tokens or 0, "cache_write": u.cache_creation_input_tokens or 0})
        return r

    client.messages.create = create
    return client, meter


def append(dst: Path, src: Path, summary: list) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("events.jsonl", "trace.jsonl"):
        f = src / name
        if f.exists() and f.stat().st_size:
            with (dst / name).open("a", encoding="utf-8") as out:
                out.write(f.read_text(encoding="utf-8"))
    s = dst / "summary.json"
    old = json.loads(s.read_text(encoding="utf-8")) if s.exists() else []
    _save_json(s, old + summary)  # 寫到一半被殺掉也不會壞（同一天重跑要讀它）


def run_wave(a, ids: list[str], model: str, seed: int, runs: int, work: Path) -> list[dict]:
    """一輪模擬：這些人物各跑 runs 段，回 summary（沙盒跑完就刪，硬碟才不會滿）。"""
    shutil.rmtree(work, ignore_errors=True)
    (work / "sandbox").mkdir(parents=True)
    secret_dir = Path(tempfile.mkdtemp(prefix="iplot-key-"))  # 不在 work 底下：沙盒的相對路徑走不到
    cmd = [sys.executable, str(HERE / "sim.py"), "--personas", str(a.root / "personas-all.json"), "--only", *ids,
           "--runs", str(runs), "--jobs", str(a.jobs), "--steps", str(a.steps), "--out", str(work), "--model", model,
           "--seed", str(seed), "--exclude-runs", str(a.root / "eval-source-runs.json"), "--keep-home"]
    try:
        _run(a, cmd, work, secret_dir)
    finally:  # 出錯也要把金鑰檔刪掉
        shutil.rmtree(secret_dir, ignore_errors=True)
    summary = finished(work / "sim.log")
    shutil.rmtree(work / "sandbox", ignore_errors=True)
    shutil.rmtree(work / "parts", ignore_errors=True)
    return summary


def _run(a, cmd: list[str], work: Path, secret_dir: Path) -> None:
    with (work / "sim.log").open("w", encoding="utf-8") as log:
        # 自己一個程序群組：逾時時連 sim.py 開的每個人物子程序一起殺掉，不會在背後繼續花錢
        proc = subprocess.Popen(cmd, cwd=HERE, env=child_env(work, secret_dir),
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=hasattr(os, "killpg"))
        try:
            proc.wait(timeout=a.wave_timeout)
        except subprocess.TimeoutExpired:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:  # Windows 沒有程序群組：只殺得到 sim.py 這一層
                proc.kill()
            proc.wait()
            log.write(f"\n（這一輪超過 {a.wave_timeout} 秒，整組殺掉）\n")


STATE = ("spend.json", "holdout-personas.json", "personas-all.json", "traj-index.jsonl", "eval-source-runs.json")


def stamp(root: Path) -> dict[str, str]:
    """root 底下帳本與名單的內容雜湊：一輪模擬前後要一樣（這段時間只有 sim.py 在跑）。
    不看修改時間：/mnt/project-files 寫完幾秒後修改時間會自己再變一次，內容沒動也會誤停（12/04）。"""
    return {n: hashlib.sha256(f.read_bytes()).hexdigest() for n in STATE if (f := root / n).exists()}


def child_env(work: Path, secret_dir: Path) -> dict:
    """sim.py 的環境：拿掉像憑證的變數，金鑰與 API 網址寫進只有自己讀得到的檔（SIM_KEY_FILE），一輪跑完就刪。"""
    from sim import risky  # noqa: PLC0415

    f = secret_dir / "key.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump({"key": os.environ.get("SIM_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"),
                   "base": os.environ.get("SIM_ANTHROPIC_BASE_URL")}, out)
    return {k: v for k, v in os.environ.items() if not risky(k)} | {"SIM_SANDBOX": str(work / "sandbox"),
                                                                     "SIM_KEY_FILE": str(f)}


def finished(log: Path) -> list[dict]:
    """sim.py 每跑完一段就印一行結果（含 usage）。從 log 讀，不靠最後的 summary.json：中途掛掉或逾時，
    已經跑完的段落與花的錢照樣算得到（還在跑就被殺掉的那幾段花的錢算不到，量很小）。"""
    return [r for _, r in read_jsonl(log)[0] if "persona" in r]


def route(work: Path, where) -> tuple[dict[str, Path], int]:
    """把一輪的紀錄照 where(persona, sim_run) 回的名字（train／held／dropped）分到 work/<名字>/。
    回（資料夾, 讀不出來而略過的行數）。"""
    dirs = {k: work / k for k in ("train", "held", "dropped")}
    for d in dirs.values():
        d.mkdir(exist_ok=True)
    skipped = 0
    for name in ("events.jsonl", "trace.jsonl"):
        good, bad = read_jsonl(work / name)
        skipped += bad
        parts: dict[str, list[str]] = {k: [] for k in dirs}
        for line, r in good:
            tags = r.get("tags") or {}
            parts[where(r.get("persona") or tags.get("persona"), r.get("sim_run") or tags.get("run_id"))].append(line)
        for k, lines in parts.items():
            (dirs[k] / name).write_text("".join(lines), encoding="utf-8")
    return dirs, skipped


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True, help="資料、帳本與索引放哪裡")
    ap.add_argument("--date", default=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d"))
    ap.add_argument("--budget", type=float, default=5.0, help="今天最多花多少美元")
    ap.add_argument("--month-cap", type=float, default=175.0,
                    help="整月上限，含保留給審查機器人的（190 扣掉月底留的 15；D195）")
    ap.add_argument("--reserve", type=float, default=20.0, help="新的一個月建帳時，保留給審查機器人的金額（算進整月上限）")
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--wave", type=int, default=20, help="每輪生幾個新人物")
    ap.add_argument("--holdout", type=float, default=0.3, help="還沒湊滿考卷人數時，新人物有幾成留作考卷")
    ap.add_argument("--holdout-target", type=int, default=300, help="「沒見過的人」考卷固定收幾個人物，收滿就不再加")
    ap.add_argument("--sonnet-share", type=float, default=0.1, help="幾成的輪次用 Sonnet 當大腦")
    ap.add_argument("--audit", type=int, default=20, help="一天請 Sonnet 抽查幾段（每輪 2 段，判不合理的不進訓練）")
    ap.add_argument("--max-odd", type=float, default=0.3, help="抽查判不合理超過這個比例就停下當天的批次")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--wave-timeout", type=int, default=3 * 3600, help="一輪最多跑幾秒，超過就整組殺掉")
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    return Day(a).run()


def _save_json(path: Path, value) -> None:
    """先寫暫存檔再換上去：寫到一半被殺掉，舊檔也還是完整的（帳本壞了就擋不住預算）。"""
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=1) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


class Day:
    def __init__(self, a):
        import audit  # noqa: PLC0415
        import grid  # noqa: PLC0415

        self.a, self.t0, self.audit, self.grid = a, time.time(), audit, grid
        self.rng = random.Random(int(a.date.replace("-", "")))
        self.month, self.ledger = a.date[:7], _load(a.root / "spend.json", {})
        self.out = {k: a.root / d / a.date for k, d in (("train", "daily"), ("held", "daily-heldout"),
                                                         ("dropped", "daily-dropped"))}
        if not (a.root / "personas-all.json").exists():
            shutil.copy(HERE / "personas.json", a.root / "personas-all.json")
        self.personas = _load(a.root / "personas-all.json", [])
        self.holdout = set(_load(a.root / "holdout-personas.json", []))
        self.dedup = grid.Dedup(self.personas)
        self.traj = audit.TrajIndex(a.root / "traj-index.jsonl")
        self.today: list[dict] = []
        self.traj_today: list[dict] = []
        self.sim_usd, self.waves, self.stop = 0.0, 0, ""
        self.sampler = grid.Sampler(self.rng)
        self.dropped = {"personas": 0, "runs": 0, "audit": 0, "broken": 0}
        self.audits: list[dict] = []
        self.bad_lines = 0
        self.audit_usd, self.base = 0.0, 0.0
        self.client, self.meter = None, {"usd": 0.0}

    def spent(self) -> float:
        return self.meter["usd"] + self.sim_usd

    def allowed(self) -> float:
        today = self.ledger.get(self.month, {}).get("days", {}).get(self.a.date, 0)
        return max(0.0, min(self.a.budget - today, self.a.month_cap - month_spent(self.ledger, self.month)))

    def save(self) -> None:
        m = self.ledger.setdefault(self.month, {"before": 0, "reserve": self.a.reserve, "days": {}})
        m["days"][self.a.date] = round(self.base + self.spent(), 4)
        _save_json(self.a.root / "spend.json", self.ledger)
        _save_json(self.a.root / "holdout-personas.json", sorted(self.holdout))
        _save_json(self.a.root / "personas-all.json", self.personas)

    def run(self) -> dict:
        a, limit = self.a, self.allowed()
        self.base = self.ledger.get(self.month, {}).get("days", {}).get(a.date, 0)
        print(f"{a.date}：今天還可以花 {limit:.2f} 美元（整月已記 {month_spent(self.ledger, self.month):.2f}／{a.month_cap}）")
        if a.dry_run or limit <= 0.1:
            return {"limit": limit}
        self.client, self.meter = client_with_meter()
        self.work = Path(tempfile.mkdtemp(prefix=f"iplot-daily-{a.date}-"))  # 每次自己一個，不碰別人放的資料夾
        try:
            self.loop(limit - 0.1)
            return self.finish()
        finally:  # 中途出錯（限流、斷線）也要把已經花的錢記進帳本，下次才不會超過上限
            self.save()
            shutil.rmtree(self.work, ignore_errors=True)

    def loop(self, room: float) -> None:
        per_wave: dict[str, float] = {}
        while time.time() - self.t0 < self.a.hours * 3600:
            model = AUDITOR if self.rng.random() < self.a.sonnet_share else WRITER  # 先決定模型，才估得準這一輪要多少
            if self.spent() + self.guess(per_wave, model) * 1.2 > room:
                self.stop = "今天的預算用完"
                return
            before = self.spent()
            try:
                ok = self.wave(model)
            except Exception as e:
                if not api_refused(e):
                    raise
                self.stop = f"Claude API 拒絕了（{e.status_code}）：{getattr(e, 'message', e)}"  # 帳戶額度到了、金鑰被停
                return
            if not ok:
                return
            per_wave[model] = max(per_wave.get(model, 0.0), self.spent() - before)
        self.stop = "時間到"

    def new_people(self, n: int) -> list[dict]:
        prefix = f"d{self.a.date[5:].replace('-', '')}-"
        attrs = self.sampler.take(n)
        avoid = [p["name"] for p in self.personas[-200:]]
        made = []
        for i in range(0, len(attrs), 10):
            made += self.grid.write(self.client, WRITER, attrs[i:i + 10], avoid)
        fresh = []
        n = sum(p["id"].startswith(prefix) for p in self.personas)
        for p in made:
            ok, _ = self.dedup.accept(p)
            if not ok:
                self.dropped["personas"] += 1
                continue
            n += 1
            p = {"id": f"{prefix}{n}", **p}
            self.personas.append(p)
            fresh.append(p)
        return fresh

    def guess(self, per_wave: dict[str, float], model: str) -> float:
        """這一輪大概要花多少：這個模型跑過就用它最貴的一輪；還沒跑過就從 Haiku 的一輪照價格比和人數比推。"""
        if model in per_wave:
            return per_wave[model]
        haiku = per_wave.get(WRITER, 0.05)
        if model == WRITER:
            return haiku
        return haiku * PRICE[model][1] / PRICE[WRITER][1] * SONNET_WAVE / self.a.wave

    def wave(self, model: str) -> bool:
        a, rng = self.a, self.rng
        self.waves += 1
        fresh = self.new_people(SONNET_WAVE if model == AUDITOR else a.wave)
        if not fresh:
            self.stop = "生不出新人物"
            return False
        self.today += fresh
        ids = [p["id"] for p in fresh]
        for pid in ids:  # 頭幾天以人物為單位挑滿 holdout-target 人，之後固定不變
            if len(self.holdout) < a.holdout_target and rng.random() < a.holdout:
                self.holdout.add(pid)
        self.save()  # sim.py 從 personas-all.json 讀人物，新的人要先寫進去
        work = self.work / f"w{self.waves}"
        before = stamp(a.root)
        summary = run_wave(a, ids, model, int(a.date.replace("-", "")) * 1000 + self.waves, 2, work)  # 第 1 段寫模組、第 2 段做今天的目的（接著用同一個資料夾）
        self.sim_usd += sum(cost(x.get("usage")) for x in summary)  # 先記錢：等一下停下來也要記得到
        if stamp(a.root) != before:  # 人物寫的程式跑在 sim.py 裡，走得出沙盒；帳本、名單被動過就不能再信
            self.stop = f"第 {self.waves} 輪跑完，{a.root} 底下的帳本或名單被改過，停下來看"
            return False
        self.sort(work, summary)
        self.save()
        bad = sum(x.get("status") != "done" for x in summary)
        print(f"第 {self.waves} 輪（{model}）：{len(ids)} 人、{len(summary)} 段、壞 {bad}，累計 {self.spent():.2f} 美元", flush=True)
        if not summary or bad > len(summary) / 2:
            self.stop = f"第 {self.waves} 輪有一半以上壞掉，停下來看"
            return False
        if self.too_odd():
            self.stop = f"Sonnet 抽查不合理超過 {self.a.max_odd:.0%}，停下來看"
            return False
        return True

    def sort(self, work: Path, summary: list[dict]) -> None:
        """比軌跡、分去處：考卷的人 → held；模式收夠了、抽查不合理、壞掉 → dropped；其餘 → train。
        每段的去處只記在 fate 一張表；軌跡、事件、summary 三處都只查這張表，查不到（沒有軌跡）一律 dropped。"""
        sess = self.audit.sessions(work / "trace.jsonl")
        fate = self.first_fate(sess, {x.get("run_id") for x in summary if x.get("status") == "done"})
        seen = {x.get("run_id") for x in summary} | set(sess)
        self.dropped["broken"] += sum(fate.get(r, "dropped") == "dropped" for r in seen)  # 壞掉、逾時、沒有軌跡
        self.check(fate, sess)  # 先抽查：被判不合理的段落不登記進軌跡索引，不佔模式的名額
        for run, s in sess.items():
            if fate[run] != "train":
                continue
            r = self.traj.add(run, s["persona"], self.a.date, s["tokens"])
            self.traj_today.append(r)
            fate[run] = "train" if r["keep"] else "dropped"
            self.dropped["runs"] += not r["keep"]
        dirs, bad = route(work, lambda persona, run: fate.get(run, "dropped"))
        self.bad_lines += bad
        for k, d in dirs.items():
            rows = [x for x in summary if fate.get(x.get("run_id"), "dropped") == k]
            if rows:
                append(self.out[k], d, rows)

    def first_fate(self, sess: dict[str, dict], done: set) -> dict[str, str]:
        """有軌跡的每一段一開始去哪：跑完的照 default（考卷的人 held，其餘 train）；壞掉、逾時的不進訓練，
        但考卷的人照樣放 held（考卷不能因為壞了就換成別人）。summary 有、軌跡沒有的不在表上。"""
        return {run: self.default(s["persona"]) if run in done or s["persona"] in self.holdout else "dropped"
                for run, s in sess.items()}

    def default(self, persona) -> str:
        """一段還沒有其他判定時的去處：考卷的人一律 held，其餘 train。"""
        return "held" if persona in self.holdout else "train"

    def check(self, fate: dict[str, str], sess: dict[str, dict]) -> None:
        """每輪抽 2 段請 Sonnet 看（一天約 audit 段）；判不合理的那段改放 dropped，不進訓練。"""
        if len(self.audits) >= self.a.audit:
            return
        by_id = {p["id"]: p for p in self.today}
        cands = [run for run, f in fate.items() if f == "train" and sess[run]["persona"] in by_id]
        before = self.meter["usd"]
        for run in self.rng.sample(cands, min(2, len(cands), self.a.audit - len(self.audits))):
            s = sess[run]
            v = {"persona": s["persona"], "run": run, **self.audit.check(self.client, by_id[s["persona"]], s, AUDITOR)}
            self.audits.append(v)
            if v.get("reasonable") == "no":
                fate[run] = "dropped"
                self.dropped["audit"] += 1
        self.audit_usd += self.meter["usd"] - before

    def too_odd(self) -> bool:
        """抽查到 6 段以上、判不合理超過三成：這天的資料可能有系統性問題，停下來。"""
        n = len(self.audits)
        return n >= MIN_AUDITS and sum(x.get("reasonable") == "no" for x in self.audits) / n > self.a.max_odd

    def finish(self) -> dict:
        def rows(k):
            return _load(self.out[k] / "summary.json", [])

        def part(k):
            r = rows(k)
            return {"folder": str(self.out[k]), "personas": len({x.get("persona") for x in r}), "runs": len(r),
                    "steps": sum(x.get("steps", 0) for x in r)}

        sess = {}
        for k in self.out:
            sess |= self.audit.sessions(self.out[k] / "trace.jsonl")
        mods = self.audit.module_stats([d / "trace.jsonl" for d in self.out.values()],
                                       [d / "events.jsonl" for d in self.out.values()], {p["id"]: p for p in self.today})
        audits = self.audits
        self.save()
        known = {r["pattern"] for r in self.traj.rows if r["date"] != self.a.date}
        day = {"date": self.a.date, "usd": round(self.spent(), 3), "persona_gen_usd": round(self.meter["usd"] - self.audit_usd, 3),
               "audit_usd": round(self.audit_usd, 3), "waves": self.waves, "stop": self.stop, "bad_lines": self.bad_lines,
               "train": part("train"), "heldout": part("held"), "dropped": part("dropped"),
               "heldout_total": len(self.holdout), "dedup": {"personas_dropped": self.dropped["personas"],
                                                             "runs_dropped": self.dropped["runs"],
                                                             "audit_dropped": self.dropped["audit"],
                                                             "broken_dropped": self.dropped["broken"]},
               "new_patterns": len({t["pattern"] for t in self.traj_today} - known),
               "audit": {"n": len(audits), "reasonable": sum(x.get("reasonable") == "yes" for x in audits),
                         "consistent": sum(x.get("consistent") == "yes" for x in audits)},
               "month_total": round(month_spent(self.ledger, self.month), 2),
               "modules": {k: v for k, v in mods.items() if k != "writes"} | {"writes": len(mods["writes"])}}
        self.out["train"].mkdir(parents=True, exist_ok=True)
        (self.out["train"] / "day.json").write_text(json.dumps(day, ensure_ascii=False, indent=1), encoding="utf-8")
        text = self.audit.report(day, self.today, sess, self.traj_today, audits, self.grid.ATTRS, random.Random(self.a.date), mods)
        (self.out["train"] / "report.md").write_text(text, encoding="utf-8")
        (self.out["train"] / "audit.json").write_text(json.dumps(audits, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(day, ensure_ascii=False))
        return day


if __name__ == "__main__":
    main()
