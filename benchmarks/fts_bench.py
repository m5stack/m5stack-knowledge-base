import sqlite3, threading, time, statistics, random
DB="file:/home/m5stack/sag-wiki/data/sag.sqlite?mode=ro"
queries=["CoreS3 主控","CoreS3 屏幕","StickS3 IMU","Core2 屏幕","CoreS3 AXP2101","Cardputer 按键","Unit CamS3 麦克风","CoreS3 Core2 屏幕","Core 系列 主控","UIFlow2 IMU 加速度","ESP32 S3 Wi Fi","MSM261 灵敏度","CoreInk 主控"]
N=200
def worker(q, out, idx):
    con=sqlite3.connect(DB, uri=True, timeout=30)
    con.execute("PRAGMA query_only=1")
    lat=[]
    for i in range(N):
        t0=time.perf_counter()
        con.execute("select rowid, bm25(chunk_fts,2,2,1) as s from chunk_fts where chunk_fts match ? order by s limit 5",(queries[(i+idx)%len(queries)],)).fetchall()
        lat.append((time.perf_counter()-t0)*1000)
    con.close(); out[idx]=lat
for th in (1,4,8,16):
    out=[None]*th; ts=[threading.Thread(target=worker,args=(q,out,i)) for i,q in enumerate(range(th))]
    t0=time.time()
    for t in ts: t.start()
    for t in ts: t.join()
    dt=time.time()-t0
    allat=[x for l in out for x in l]
    allat.sort()
    qps=len(allat)/dt
    print(f"threads={th:2d} n={len(allat)} qps={qps:.1f} p50={statistics.median(allat):.1f}ms p95={allat[int(len(allat)*0.95)]:.1f}ms p99={allat[int(len(allat)*0.99)]:.1f}ms max={max(allat):.1f}ms")
