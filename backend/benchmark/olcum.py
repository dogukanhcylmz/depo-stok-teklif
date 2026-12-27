"""Performans ölçümü: RAM/CPU, gecikme, iş hacmi ve 1x/10x karşılaştırması.

Çalıştırma (backend klasöründen, tek komut):
    .venv/Scripts/python benchmark/olcum.py

Ne yapar:
- `depo-perf` adlı AYRI bir compose projesi açar (portlar 18081/18082/18080, ayrı
  veritabanı volume'u). Sunum ortamına (depo-stok-teklif) dokunmaz. Bitince yalnızca
  kendi açtığı ortamı `down -v` ile kapatır.
- Senaryoları sırayla çalıştırır, her senaryo sırasında `docker stats` örnekler.
- Sonuçları benchmark/sonuc/olcum.json ve benchmark/sonuc/explain.txt dosyalarına yazar.

pytest içinde çalışmaz (dosya adı test_ ile başlamaz). Yalnızca stdlib + httpx kullanır.
Yük: sabit hızlı (open-loop) gönderim; aynı anda en fazla MAX_IN_FLIGHT istek açık kalır
(makineyi boğmamak için). 1x = 10 istek/sn, 10x = 100 istek/sn.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import statistics
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
OUT = HERE / "sonuc"
PROJECT = "depo-perf"
COMPOSE = ["docker", "compose", "-p", PROJECT, "-f", str(BACKEND.parent / "docker-compose.yml"),
           "-f", str(HERE / "docker-compose.perf.yml")]
DB_CONTAINER = f"{PROJECT}-db-1"
APIS = ["http://localhost:18081", "http://localhost:18082"]
KEY_A = {"X-Api-Key": "test-anahtar-sirket-a"}   # seed.json'daki sahte deneme anahtarları
KEY_B = {"X-Api-Key": "test-anahtar-sirket-b"}
RATE_1X = 10
MAX_IN_FLIGHT = 32
LOAD_SECONDS = 40

stats_log: list[dict] = []   # docker stats örnekleri: {t, name, cpu, mem_mb}


# ---------------------------------------------------------------- yardımcılar
def sh(cmd: list[str], check: bool = True, **kw) -> str:
    """Komutu çalıştırır, stdout döner."""
    return subprocess.run(cmd, check=check, capture_output=True, text=True, encoding="utf-8", **kw).stdout


def psql(sql: str) -> str:
    """Ölçüm veritabanında SQL çalıştırır (yalnızca depo-perf-db-1)."""
    return sh(["docker", "exec", "-i", DB_CONTAINER, "psql", "-U", "depo", "-d", "depo", "-tA",
               "-v", "ON_ERROR_STOP=1"], input=sql).strip()


def pct(values: list[float], p: float) -> float | None:
    """Yüzdelik (en yakın sıra yöntemi), ms cinsinden yuvarlanmış."""
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))] * 1000, 1)


def now_iso(offset_s: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")


def _parse_mem(text: str) -> float:
    """'123.4MiB / 7.6GiB' -> 123.4 (MB)."""
    used = text.split("/")[0].strip()
    for unit, mult in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1024 / 1024)):
        if used.endswith(unit):
            return float(used[: -len(unit)]) * mult
    return 0.0


def stats_sampler(stop: threading.Event) -> None:
    """docker stats'ı sürekli örnekler (her çağrı ~1-2 sn sürer). CPU %100 = bir çekirdek."""
    while not stop.is_set():
        out = sh(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"], check=False)
        t = time.time()
        for line in out.splitlines():
            name, cpu, mem = line.split("|")
            if name.startswith(PROJECT + "-") and "migrate" not in name:
                stats_log.append({"t": t, "name": name.removeprefix(PROJECT + "-").removesuffix("-1"),
                                  "cpu": float(cpu.rstrip("%") or 0), "mem_mb": _parse_mem(mem)})


def stats_between(t0: float, t1: float) -> dict:
    """Bir senaryo aralığındaki konteyner başına ortalama/en yüksek CPU ve en yüksek RAM."""
    result = {}
    for name in ("api1", "api2", "db", "web"):
        rows = [r for r in stats_log if r["name"] == name and t0 <= r["t"] <= t1]
        if rows:
            result[name] = {"cpu_ort": round(statistics.mean(r["cpu"] for r in rows), 1),
                            "cpu_max": round(max(r["cpu"] for r in rows), 1),
                            "ram_max_mb": round(max(r["mem_mb"] for r in rows), 1),
                            "ornek": len(rows)}
    return result


async def open_loop(rate: float, seconds: float, make_request) -> dict:
    """Saniyede `rate` istek başlatır; aynı anda en fazla MAX_IN_FLIGHT açık kalır.

    make_request(i) -> coroutine; (tür, başarılı mı, süre sn) döner.
    Yarı dolu kuyrukta istek bekletilirse (sınır doluysa) bu da gecikmeye yansır.
    """
    sem = asyncio.Semaphore(MAX_IN_FLIGHT)
    results: list[tuple[str, bool, float]] = []
    tasks = []

    async def one(i: int) -> None:
        async with sem:
            results.append(await make_request(i))

    start = time.perf_counter()
    i = 0
    while (elapsed := time.perf_counter() - start) < seconds:
        target = int(elapsed * rate)
        while i <= target:
            tasks.append(asyncio.create_task(one(i)))
            i += 1
        await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    wall = time.perf_counter() - start
    summary = {"istenen_hiz": rate, "sure_sn": round(wall, 1), "gonderilen": i}
    for kind in sorted({r[0] for r in results}):
        ok = [r[2] for r in results if r[0] == kind and r[1]]
        bad = sum(1 for r in results if r[0] == kind and not r[1])
        summary[kind] = {"basarili": len(ok), "hata": bad, "basarili_sn": round(len(ok) / wall, 1),
                         "p50_ms": pct(ok, 50), "p95_ms": pct(ok, 95), "max_ms": pct(ok, 100)}
    return summary


async def timed(client: httpx.AsyncClient, kind: str, method: str, url: str, ok_codes=(200, 201, 202), **kw):
    t = time.perf_counter()
    try:
        r = await client.request(method, url, **kw)
        return kind, r.status_code in ok_codes, time.perf_counter() - t
    except httpx.HTTPError:
        return kind, False, time.perf_counter() - t


def movement(company_wh: str, sku: str, kind: str = "Receipt", qty: int = 1, occurred: str | None = None) -> dict:
    m = {"movementId": f"perf-{uuid.uuid4().hex[:16]}", "type": kind, "warehouseId": company_wh,
         "sku": sku, "quantity": qty, "unit": "ADET", "occurredAt": occurred or now_iso()}
    if kind == "Receipt":
        m["unitCost"] = 1.25
    return m


async def stock_row(client, base, headers, wh, sku) -> dict:
    r = await client.get(f"{base}/stock/{wh}/{sku}", headers=headers)
    r.raise_for_status()
    return r.json()


async def reflect_lag(client, headers, wh, sku, poll=0.02, timeout=60.0) -> float | None:
    """Kabulden stoğa yansımaya geçen süre: hareket bir kopyaya gönderilir, diğer kopyadan
    movementCount artana kadar okunur (iki kopya aynı veritabanını görür)."""
    before = (await stock_row(client, APIS[1], headers, wh, sku))["movementCount"]
    t = time.perf_counter()
    r = await client.post(f"{APIS[0]}/movements", headers=headers, json=[movement(wh, sku)])
    r.raise_for_status()
    while time.perf_counter() - t < timeout:
        if (await stock_row(client, APIS[1], headers, wh, sku))["movementCount"] > before:
            return time.perf_counter() - t
        await asyncio.sleep(poll)
    return None


async def wait_drain(client, company: str, headers, warehouses, timeout=300.0) -> float:
    """Kuyruk boşalana kadar geçen süre: stok ekranındaki movementCount toplamı, şirketin
    veritabanındaki hareket sayısına eşit olunca bütün hareketler stoğa yansımıştır.
    (Ölçümde transfer gönderilmez; transfer iki depoda sayılırdı.)"""
    t = time.perf_counter()
    while time.perf_counter() - t < timeout:
        total = int(psql(f"SELECT count(*) FROM movements WHERE company_id = '{company}'"))
        shown = 0
        for wh in warehouses:
            rows = (await client.get(f"{APIS[0]}/stock/{wh}", headers=headers)).json()
            shown += sum(r["movementCount"] for r in rows)
        if shown == total and psql("SELECT count(*) FROM recalc_jobs") == "0":
            return time.perf_counter() - t
        await asyncio.sleep(0.2)
    return float("nan")


# ---------------------------------------------------------------- senaryolar
async def scenario_movements(client, rate: float) -> dict:
    """POST /movements: tek hareketli istekler, iki kopyaya dönüşümlü; %80 giriş, %20 çıkış.
    Aynı anda B şirketinde 2 sn'de bir yansıma süresi ölçülür (sistem yüklüyken)."""
    skus = ["CVT-100", "KBL-110", "KLM-025"]

    async def req(i):
        kind = "Issue" if i % 5 == 0 else "Receipt"
        body = [movement(random.choice(["ank", "ist"]), random.choice(skus), kind, random.randint(1, 5))]
        return await timed(client, "movements", "POST", f"{APIS[i % 2]}/movements", headers=KEY_A, json=body)

    lags: list[float] = []
    stop = asyncio.Event()

    async def prober():
        while not stop.is_set():
            lag = await reflect_lag(client, KEY_B, "brs", "CVT-100")
            if lag is not None:
                lags.append(lag)
            await asyncio.sleep(2)

    probe = asyncio.create_task(prober())
    t_load = time.perf_counter()
    result = await open_loop(rate, LOAD_SECONDS, req)
    stop.set()
    await probe
    # Yük bittikten sonra son hareketlerin stoğa yansıması ne kadar sürdü?
    result["yuk_sonrasi_bosalma_sn"] = round(await wait_drain(client, "sirket-a", KEY_A, ["ank", "ist"]), 2)
    result["yuk_toplam_sn"] = round(time.perf_counter() - t_load, 1)
    result["yansima_yukte"] = {"ornek": len(lags), "p50_ms": pct(lags, 50), "p95_ms": pct(lags, 95)}
    result["toplam_hareket_sirket_a"] = int(psql("SELECT count(*) FROM movements WHERE company_id='sirket-a'"))
    return result


async def scenario_lag_idle(client, n=15) -> dict:
    lags = [lag for _ in range(n) if (lag := await reflect_lag(client, KEY_B, "brs", "CVT-100")) is not None]
    return {"ornek": len(lags), "p50_ms": pct(lags, 50), "p95_ms": pct(lags, 95)}


REPLAY_SQL = ("SELECT movement_id, type, warehouse_id, to_warehouse_id, quantity, quantity_units, unit_cost, "
              "occurred_at FROM movements WHERE company_id = '{c}' AND sku = '{s}' ORDER BY occurred_at, movement_id")


def explain_ms(sql: str) -> float:
    plan = json.loads(psql(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}"))
    return round(plan[0]["Execution Time"], 2)


async def scenario_history(client) -> list[dict]:
    """Aynı üründe geçmiş uzadıkça yeniden hesap süresi (B şirketi, CVT-100, izm deposu).
    Geçmiş 500'lük toplu isteklerle doldurulur (eski tarihli girişler), kuyruk boşalınca
    yeni bir hareketin yansıma süresi (= kuyruk + tam replay + yazma) 5 kez ölçülür."""
    out = []
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    seq = 0
    for target in (100, 1000, 10000):
        current = int(psql("SELECT count(*) FROM movements WHERE company_id='sirket-b' AND sku='CVT-100'"))
        need = max(0, target - current - 5)   # ölçüm hareketleri de sayıya girer
        for start in range(0, need, 500):
            batch = []
            for _ in range(min(500, need - start)):
                seq += 1
                batch.append(movement("izm", "CVT-100", "Receipt", 1, (base + timedelta(seconds=seq)).isoformat().replace("+00:00", "Z")))
            (await client.post(f"{APIS[seq % 2]}/movements", headers=KEY_B, json=batch, timeout=120)).raise_for_status()
        await wait_drain(client, "sirket-b", KEY_B, ["izm", "brs"])
        lags = [lag for _ in range(5) if (lag := await reflect_lag(client, KEY_B, "izm", "CVT-100")) is not None]
        n = int(psql("SELECT count(*) FROM movements WHERE company_id='sirket-b' AND sku='CVT-100'"))
        out.append({"gecmis_hareket": n, "yansima_p50_ms": pct(lags, 50), "yansima_max_ms": pct(lags, 100),
                    "replay_sorgusu_ms": explain_ms(REPLAY_SQL.format(c="sirket-b", s="CVT-100"))})
    return out


async def scenario_reads_quotes(client, rate: float) -> dict:
    """GET /stock/ank ve POST /quotes yarı yarıya, iki kopyaya dönüşümlü."""
    async def req(i):
        # Çift i okuma, tek i teklif; kopya (i // 2) ile seçilir ki her tür iki kopyaya da düşsün.
        base = APIS[(i // 2) % 2]
        if i % 2 == 0:
            return await timed(client, "get_stock", "GET", f"{base}/stock/ank", headers=KEY_A)
        body = {"quoteId": f"perf-{uuid.uuid4().hex[:12]}", "customerId": "mus-2", "warehouseId": "ank",
                "lines": [{"sku": "CVT-100", "quantity": 10, "unit": "ADET"},
                          {"sku": "KBL-110", "quantity": 2, "unit": "KOLI"}]}
        return await timed(client, "post_quote", "POST", f"{base}/quotes", headers=KEY_A, json=body)
    return await open_loop(rate, 30, req)


async def scenario_concurrent_accept(client) -> dict:
    """Aynı ürüne 20 teklif aynı anda kabul edilir; toplam istek kullanılabilir stoğun ~2 katı.
    Kural: rezerv kullanılabilir stoğu aşmamalı; fazlası 409 almalı."""
    (await client.post(f"{APIS[0]}/movements", headers=KEY_A, json=[movement("ist", "CVT-100", "Receipt", 200)])).raise_for_status()
    await wait_drain(client, "sirket-a", KEY_A, ["ank", "ist"])
    before = await stock_row(client, APIS[0], KEY_A, "ist", "CVT-100")
    avail = before["available"]
    qty = max(1, avail // 10)
    ids = []
    for i in range(20):
        qid = f"perf-acc-{uuid.uuid4().hex[:10]}"
        r = await client.post(f"{APIS[i % 2]}/quotes", headers=KEY_A, json={
            "quoteId": qid, "customerId": "mus-2", "warehouseId": "ist",
            "lines": [{"sku": "CVT-100", "quantity": qty, "unit": "ADET"}]})
        r.raise_for_status()
        assert not r.json()["requiresApproval"], r.json()
        ids.append(qid)

    async def accept(i, qid):
        t = time.perf_counter()
        r = await client.post(f"{APIS[i % 2]}/quotes/{qid}/accept", headers=KEY_A)
        return r.status_code, time.perf_counter() - t

    t0 = time.perf_counter()
    res = await asyncio.gather(*(accept(i, q) for i, q in enumerate(ids)))
    wall = time.perf_counter() - t0
    after = await stock_row(client, APIS[1], KEY_A, "ist", "CVT-100")
    accepted = sum(1 for code, _ in res if code == 200)
    return {"teklif": 20, "teklif_basi_adet": qty, "kullanilabilir_once": avail,
            "kabul_200": accepted, "red_409": sum(1 for c, _ in res if c == 409),
            "diger": sorted({c for c, _ in res if c not in (200, 409)}),
            "toplam_sure_ms": round(wall * 1000, 1),
            "istek_p50_ms": pct([d for _, d in res], 50), "istek_max_ms": pct([d for _, d in res], 100),
            "rezerv_artisi": after["reserved"] - before["reserved"], "kullanilabilir_sonra": after["available"],
            "stok_asilmadi": (after["reserved"] - before["reserved"] == accepted * qty
                              and accepted * qty <= avail and after["available"] >= 0
                              and after["reserved"] <= after["onHand"] - after["quarantined"])}


def fill_and_explain() -> dict:
    """Dolu veride EXPLAIN (ANALYZE, BUFFERS). Doldurma SQL ile yapılır (API ile 100 bin hareket
    dakikalar sürerdi): A şirketine 85 bin eski tarihli hareket + 20 bin teklif kopyası.
    Not: SQL ile eklenen satırlar yeniden hesaplanmaz; yalnızca sorgu planı içindir."""
    psql("""
    INSERT INTO movements (company_id, movement_id, type, warehouse_id, sku, quantity, unit,
                           quantity_units, unit_cost, occurred_at)
    SELECT 'sirket-a', 'fill-' || g, 'Receipt', (ARRAY['ank','ist'])[1 + g % 2],
           (ARRAY['CVT-100','KBL-110','KLM-025'])[1 + g % 3], 1, 'ADET', 1, 1.25,
           timestamptz '2020-01-01' + g * interval '1 minute'
      FROM generate_series(1, 85000) g;
    CREATE TEMP TABLE tq AS
      SELECT q.*, g FROM quotes q CROSS JOIN generate_series(1, 20000) g
       WHERE (q.company_id, q.quote_id) = (SELECT company_id, quote_id FROM quotes WHERE company_id='sirket-a' LIMIT 1);
    UPDATE tq SET quote_id = 'fill-' || g, created_at = now() - g * interval '1 minute';
    ALTER TABLE tq DROP COLUMN g;
    INSERT INTO quotes SELECT * FROM tq;
    ANALYZE movements; ANALYZE quotes; ANALYZE stock_levels; ANALYZE products;
    """)
    counts = {"movements": int(psql("SELECT count(*) FROM movements")),
              "quotes": int(psql("SELECT count(*) FROM quotes")),
              "replay_a_cvt100_satir": int(psql("SELECT count(*) FROM movements WHERE company_id='sirket-a' AND sku='CVT-100'"))}
    queries = {
        "replay": REPLAY_SQL.format(c="sirket-a", s="CVT-100"),
        "depo_stok_listesi": """SELECT p.sku, p.name, COALESCE(s.on_hand,0), COALESCE(s.reserved,0),
              COALESCE(s.quarantined,0), COALESCE(s.stock_value,0), COALESCE(s.movement_count,0)
              FROM products p LEFT JOIN stock_levels s ON s.company_id = p.company_id AND s.sku = p.sku
              AND s.warehouse_id = 'ank' WHERE p.company_id = 'sirket-a' ORDER BY p.sku""",
        "teklif_listesi": """SELECT * FROM quotes WHERE company_id = 'sirket-a'
              AND (CAST(NULL AS text) IS NULL OR status = NULL) ORDER BY created_at DESC, quote_id LIMIT 50""",
    }
    text_out = []
    for name, sql in queries.items():
        plan = psql(f"EXPLAIN (ANALYZE, BUFFERS) {sql}")
        text_out.append(f"=== {name} ===\n{sql}\n\n{plan}\n")
    (OUT / "explain.txt").write_text("\n".join(text_out), encoding="utf-8")
    return counts


async def main() -> None:
    OUT.mkdir(exist_ok=True)
    results: dict = {"baslangic": now_iso()}
    info = sh(["docker", "info", "--format", "{{.NCPU}}|{{.MemTotal}}|{{.OperatingSystem}}"]).strip().split("|")
    results["makine"] = {"docker_cpu": int(info[0]), "docker_ram_gb": round(int(info[1]) / 1024**3, 1), "docker_os": info[2],
                         "host_cpu": os.environ.get("PROCESSOR_IDENTIFIER", "?"), "host_cekirdek": os.cpu_count()}

    print("Ayrı ölçüm ortamı açılıyor (depo-perf)...", flush=True)
    sh(COMPOSE + ["up", "-d", "--wait"], cwd=BACKEND)
    stop = threading.Event()
    sampler = threading.Thread(target=stats_sampler, args=(stop,), daemon=True)
    sampler.start()
    try:
        limits = httpx.Limits(max_connections=MAX_IN_FLIGHT + 8)
        async with httpx.AsyncClient(timeout=30, limits=limits) as client:
            for base in APIS:   # iki kopya da hazır mı?
                for _ in range(60):
                    try:
                        if (await client.get(f"{base}/me", headers=KEY_A)).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)

            async def phase(name, coro):
                print(f"- {name}", flush=True)
                t0 = time.time()
                value = await coro
                results[name] = {"sonuc": value, "kaynak": stats_between(t0, time.time())}

            async def idle():
                await asyncio.sleep(20)
                return "20 sn boşta"

            await phase("bosta", idle())
            await phase("yansima_bosta", scenario_lag_idle(client))
            await phase("hareket_1x", scenario_movements(client, RATE_1X))
            await phase("hareket_10x", scenario_movements(client, RATE_1X * 10))
            await phase("okuma_teklif_1x", scenario_reads_quotes(client, RATE_1X))
            await phase("okuma_teklif_10x", scenario_reads_quotes(client, RATE_1X * 10))
            await phase("eszamanli_kabul", scenario_concurrent_accept(client))
            await phase("gecmis_uzunlugu", scenario_history(client))
        print("- dolu veride EXPLAIN", flush=True)
        results["explain_veri"] = fill_and_explain()
    finally:
        stop.set()
        sampler.join(timeout=10)
        results["bitis"] = now_iso()
        (OUT / "olcum.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        if "--birak" not in sys.argv:
            print("Ölçüm ortamı kapatılıyor (yalnızca depo-perf)...", flush=True)
            sh(COMPOSE + ["down", "-v"], cwd=BACKEND)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
