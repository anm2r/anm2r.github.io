"""Import a local award snapshot without replacing more recent observations."""
from pathlib import Path
import sys,json,sqlite3,argparse
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rased import awards, db, timeutil

def ingest(src,dest):
    if src.resolve()==dest.resolve():
        raise ValueError("Select separate files")
    source=sqlite3.connect(src.resolve().as_uri()+"?mode=ro",uri=True)
    target=db.connect(dest)
    n=0
    try:
        target.execute("BEGIN IMMEDIATE")
        for ref,meta,observed,raw in source.execute("""SELECT w.ref,w.meta,h.observed,h.snapshot
                FROM award_watch w JOIN award_history h ON h.ref=w.ref AND h.revision=w.revision"""):
            last=target.execute("select checked from award_watch where ref=? and revision>0",(ref,)).fetchone()
            if last and last[0] and last[0]>=observed:
                continue
            record=json.loads(meta)
            if record.get("ref")!=ref:
                raise ValueError("Invalid reference")
            awards.enqueue(target,record,observed)
            awards.save(target,ref,json.loads(raw),timeutil.from_iso(observed))
            n+=1
        target.commit()
    finally:
        source.close()
        target.close()
    return n

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("source",type=Path)
    ap.add_argument("destination",type=Path)
    args=ap.parse_args()
    print(ingest(args.source,args.destination))

