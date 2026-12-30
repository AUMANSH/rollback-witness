"""Build a self-contained HTML report from local Rollback Witness runs."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

from checks import witness as rw


TICKETS = Path(__file__).resolve().parent / "examples" / "sqlite-tickets"
STALE_LABELS = """-- Deliberate fault for the synthetic ticket example.
UPDATE tickets SET label = (SELECT label FROM ticket_labels WHERE ticket_labels.id = tickets.id)
WHERE id IN (SELECT id FROM ticket_labels);
"""


RESERVATIONS = TICKETS.parent / "sqlite-reservations"
STALE_STOCK = """-- Synthetic fault. Restore pre-deployment counts at one site.
UPDATE stock SET held = (
    SELECT held FROM prior WHERE prior.warehouse = stock.warehouse AND prior.sku = stock.sku
) WHERE warehouse = 'south';
"""


LOTS = TICKETS.parent / "sqlite-lots"
STALE_LOT = """-- A rollback replaces live reservations with the opening audit balance.
UPDATE lots SET reserved = (
    SELECT reserved FROM audit_start AS a
    WHERE (a.warehouse, a.sku, a.batch) = (lots.warehouse, lots.sku, lots.batch)
) WHERE warehouse = 'south';
"""


def demo(warehouse=False, *, middle=False):
    """Run the same check twice. Only the rollback differs between these copies."""
    if warehouse and middle:
        raise rw.Problem("Choose either the two-site or the three-site warehouse demo.")
    if middle:
        source, rollback, fault = LOTS, "002_audit.down.sql", STALE_LOT
    elif warehouse:
        source, rollback, fault = RESERVATIONS, "002_bin.down.sql", STALE_STOCK
    else:
        source, rollback, fault = TICKETS, "003_priority/down.sql", STALE_LABELS
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        results = []
        writes = []
        for variant in ("stale", "repaired"):
            folder = shutil.copytree(source, root / variant / source.name)
            down = folder / rollback
            if variant == "stale":
                down.write_text(fault + down.read_text(encoding="utf8"), encoding="utf8")
            changed = {down.relative_to(root).as_posix()}
            result, = rw.check(root, changed, probe=True, exports=writes)
            results.append(result)
        if ([r["status"] for r in results] != ["fail", "pass"] or not writes
                or results[0]["runs"][0]["status"] != "pass" or results[0]["line"] != 2
                or results[0]["scenario"] != "probe"
                or not any(r.get("probe") == results[0]["probe"] for r in results[1]["runs"])):
            raise rw.Problem("The demo could not verify both the failure and its repair.")
        if middle or warehouse:
            expected = ["first", "last", "middle"] if middle else ["first", "last"]
            trials = results[0]["runs"][1:]
            if ([r["probe"].get("edge") for r in trials] != expected
                    or any(r["probe"]["operation"] != "update" for r in trials)
                    or any(r["status"] != "pass" for r in trials[:-1])):
                raise rw.Problem("The warehouse updates did not isolate the expected key.")
        return results, writes[0]


def render(results, demo_write=None):
    data = {"versions": results, "demonstration": demo_write}
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return PAGE.replace("PAYLOAD_HERE", payload)


PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Rollback Witness · Replay report</title>
<style>
:root{color-scheme:light;--ink:#172536;--dim:#536579;--line:#d9e1e8;--canvas:#f3f6f8;--accent:#006f68;--green:#08715c;--red:#ae3923;--navy:#102538;--mono:ui-monospace,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--canvas);color:var(--ink);font:15px/1.5 "Segoe UI",system-ui,sans-serif}
.wrap{max-width:1190px;margin:auto;padding:0 28px}header{background:var(--navy);color:white}
header .wrap,.brand,.tools,.top,.tags,.metrics,.row,.sectionhead,footer{display:flex;align-items:center;gap:12px}
header .wrap,.top,.sectionhead,footer{justify-content:space-between}header .wrap{min-height:68px}.brand{font-size:18px;font-weight:650;letter-spacing:-.4px}.brand svg{color:#72e2c4}
.tools{font-size:13px;color:#c3d5df}button,input{font:inherit;color:inherit}button{cursor:pointer;border:1px solid var(--line);border-radius:7px;background:white;padding:8px 14px;font-weight:600;font-size:13px}
button:hover{background:#eef3f5}button:focus-visible,input:focus-visible{outline:3px solid #159c92;outline-offset:3px}header button{background:transparent;color:white;border-color:#617486}header button:hover{background:#284358}
h1,h2,h3,p{margin:0}h1{font-size:clamp(25px,3vw,36px);line-height:1.2;letter-spacing:-1.1px;margin:7px 0 10px}h2{font-size:19px;letter-spacing:-.45px}h3,.eyebrow{font-size:11px;letter-spacing:1.35px;text-transform:uppercase;font-weight:750;color:var(--dim)}.eyebrow{color:var(--accent)}
.top{margin:30px 0 23px;align-items:flex-end}.sub{max-width:755px;color:var(--dim)}.metrics{background:white;border:1px solid var(--line);border-radius:12px;padding:16px 0;gap:0}
.metric{flex:1;padding:0 24px;border-left:1px solid var(--line)}.metric:first-child{border:0}.metric b{display:block;font-size:27px;font-variant-numeric:tabular-nums;line-height:1.25}
.metric span{font-size:13px;color:var(--dim)}.bad{color:var(--red)}.good{color:var(--green)}
.grid{display:grid;grid-template-columns:minmax(0, .93fr) minmax(0,1.4fr);gap:18px;margin-top:20px;align-items:start}
.box{background:white;border:1px solid var(--line);border-radius:12px;overflow:hidden;box-shadow:0 3px 10px #15253604;min-width:0}
.filter{padding:17px 18px 14px}.filter input{border:1px solid #cbd5df;border-radius:7px;margin:12px 0;width:100%;padding:9px 12px;font-size:14px}
.tags{gap:5px;flex-wrap:wrap}.tags button{border-color:transparent;border-radius:6px;color:var(--dim);padding:5px 10px}.tags button[aria-pressed=true]{background:var(--navy);color:white}
#list{overflow:auto;max-height:480px;border-top:1px solid var(--line)}.item{padding:13px 18px;text-align:left;width:100%;border:0;border-bottom:1px solid #e8edf0;border-radius:0;font-size:14px;display:block}
.item[aria-pressed=true]{background:#e8f6f3;box-shadow:inset 4px 0 var(--accent)}.item:focus-visible{outline-offset:-4px}.row{justify-content:space-between}
.mono,code,pre{font-family:var(--mono);font-size:13px}.mono{font-weight:400;overflow-wrap:anywhere;color:var(--dim);display:block;margin-top:5px;font-size:12px}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:11px;line-height:1.5;font-weight:700;border-radius:5px;padding:3px 8px;background:#e6f5ed;color:var(--green);white-space:nowrap}
.pill:before{content:"";width:6px;height:6px;background:currentColor;border-radius:50%}.fail{color:var(--red);background:#ffebe5}.error{color:#875313;background:#fff2d5}
#details{padding:22px 24px}#details h2{overflow-wrap:anywhere;font-size:21px}#details h3{margin:19px 0 9px}.callout{border-radius:8px;background:#f0f6f5;padding:14px 16px;margin-top:16px;font-size:14px;overflow-wrap:anywhere}
.callout.fail{background:#fff1ea;color:#803322}.callout.error{background:#fff6e4;color:#805617}.callout strong{display:block;margin-bottom:4px}.callout .mono{color:inherit}.primary{background:var(--accent);color:white;border:0;margin-top:14px}.primary:hover{background:#035e59}
.table{overflow:auto}table{font-size:13px;border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{padding:9px 8px;text-align:right;border-bottom:1px solid #e5eaef}td:first-child,th:first-child{text-align:left;overflow-wrap:anywhere}th{font-size:12px;color:var(--dim);font-weight:600;background:#f5f7fa}
pre{background:var(--navy);padding:16px;color:#e0f5f5;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;line-height:1.65}
small,.footnote,footer{font-size:12px;color:var(--dim)}.footnote{margin-top:14px}footer{padding:20px 0 30px;flex-wrap:wrap}.empty{padding:24px 18px;color:var(--dim)}
@media(max-width:780px){.wrap{padding:0 15px}.grid{grid-template-columns:1fr}.top{margin:23px 0 18px}.tools span{display:none}#list{max-height:250px}.metric{padding:0 12px}.metrics{display:grid;grid-template-columns:1fr 1fr;row-gap:12px}.metric:nth-child(odd){border:0}.metric b{font-size:23px}#details{padding:18px 15px}.sub{font-size:14px}.sectionhead{flex-wrap:wrap}.brand{font-size:16px}}
@media print{.tools,.filter input,.tags,.primary{display:none}#list{max-height:none}.box{break-inside:avoid}body{background:white}.grid{display:block}.item:not([aria-pressed=true]){display:none}.grid .box:first-child{display:none}header{background:white;color:black}}
</style></head><body>
<header><div class="wrap"><div class="brand">
<svg viewBox="0 0 32 32" width="31" height="31" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 13a12 12 0 1 1 1 11M4 5v8h8"/><path d="m11 17 4 4 7-8"/></svg> Rollback Witness
</div><div class="tools"><span>Offline report</span><button id="print">Print selection</button></div></div></header>
<main class="wrap">
<div class="top"><div><div class="eyebrow" id="context">SQLite / Replay report</div><h1 id="title">Rollback analysis</h1><p id="subtitle" class="sub"></p></div></div>
<div id="metrics" class="metrics"></div>
<div class="grid">
<section class="box" aria-label="Replay browser">
<div class="filter"><div class="sectionhead"><h2>Replays</h2><small id="count" aria-live="polite"></small></div>
<input id="query" type="search" placeholder="Search migration, table or operation" aria-label="Search replays">
<div id="filters" class="tags" role="group" aria-label="Filter by result"></div></div>
<div id="list"></div></section>
<section class="box" id="details" aria-live="polite" aria-label="Replay details"></section>
</div>
<footer><span>SQLite in memory · Synthetic records · Row values omitted</span><span>Each replay starts from a fresh database.</span></footer>
<noscript>Enable JavaScript to browse this offline report.</noscript>
</main>
<script type="application/json" id="data">PAYLOAD_HERE</script>
<script>
'use strict';
const $=id=>document.getElementById(id);
const {versions,demonstration}=JSON.parse($('data').textContent);
const rows=versions.flatMap(v=>(v.runs||[v]).map(r=>({...r,coverage:v.probes})));
const statusName={pass:'Passed',fail:'Failed',error:'Incomplete'};
const label=r=>r.probe ? r.probe.operation[0].toUpperCase()+r.probe.operation.slice(1)+' '+r.probe.table+(r.probe.column?'.'+r.probe.column:'')+(r.probe.edge?' ('+r.probe.edge+' key)':'') : r.scenario==='baseline'?'Baseline':'Application workload';
const count=s=>rows.filter(r=>r.status===s).length;
const risk=count('fail')+count('error');
const omissions=versions.reduce((a,v)=>a+(v.probes?v.probes.planned-v.probes.tested:0),0);
function add(parent,tag,text,cls){
  const e=document.createElement(tag);if(cls)e.className=cls;
  if(text!==undefined)e.textContent=text;
  parent.append(e);return e;
}
function badge(parent,r){add(parent,'span',statusName[r.status],'pill '+r.status)}
function metric(text,n,cls){const e=add($('metrics'),'div',undefined,'metric');add(e,'b',n,cls);add(e,'span',text)}
if(demonstration && versions[0].probe.table==='lots'){
  $('context').textContent='Stock audit / Verified comparison';
  $('title').textContent='Two warehouses pass. The middle one loses a reservation.';
  $('subtitle').textContent='One batch spans three sites. Both boundary edits survive, but the rollback restores an old audit balance at the middle key. Compare the same edit after the repair.';
}else if(demonstration && versions[0].probe.table==='stock'){
  $('context').textContent='Inventory / Verified comparison';
  $('title').textContent='One reservation disappears at the second warehouse.';
  $('subtitle').textContent='Two warehouses stock the same product. The first update survives. Compare the last key before and after removing the stale restore from the rollback.';
}else if(demonstration){
  $('context').textContent='Ticket migration / Verified comparison';
  $('title').textContent='Two tickets survive. One edit disappears.';
  $('subtitle').textContent='Restoring an old label overwrites a change made after deployment. Compare the same generated update before and after repairing the rollback.';
}else{
  $('title').textContent=!rows.length?'No migrations selected':risk?'Review the flagged replays':'All completed replays passed';
  $('subtitle').textContent='Select a replay to inspect its rollback, table counts and probe coverage. Results apply to the sampled records and writes.';
}
metric('Replays',rows.length);metric('Passed',count('pass'),'good');metric('Failed',count('fail'),count('fail')?'bad':'');metric('Incomplete',count('error'));metric('Skipped probes',omissions);
let filter='All', selected=rows.find(r=>r.status!=='pass')||rows[0];
const filters=['All','Findings','Passed'];
for(const name of filters){const b=add($('filters'),'button',name);b.onclick=()=>{filter=name;refresh()}}
function refresh(){
  const q=$('query').value.trim().toLowerCase();
  const visible=rows.filter(r=>(filter==='All'||(filter==='Passed')===(r.status==='pass'))&&
    [r.migration,r.path,label(r),r.scenario,...Object.keys(r.rows),...r.issues.map(i=>i.message)].join(' ').toLowerCase().includes(q));
  if(!visible.includes(selected))selected=visible[0];
  $('count').textContent=visible.length+' of '+rows.length;
  for(const b of $('filters').children)b.setAttribute('aria-pressed',String(b.textContent===filter));
  const list=$('list');list.replaceChildren();
  if(!visible.length)add(list,'p','No matching replays.','empty');
  for(const r of visible){
    const b=add(list,'button',undefined,'item');b.setAttribute('aria-pressed',String(r===selected));
    const head=add(b,'span',undefined,'row');add(head,'span',label(r));badge(head,r);add(b,'span',r.migration,'mono');
    b.onclick=()=>{selected=r;for(const el of list.children)el.setAttribute('aria-pressed',String(el===b));detail()};
  }
  detail();
}
function detail(){
  const p=$('details'),r=selected;p.replaceChildren();
  if(!r){add(p,'p',rows.length?'Change the filter or clear your search.':'No runs were recorded.','empty');return}
  const head=add(p,'div',undefined,'sectionhead');add(head,'h2',label(r));badge(head,r);
  add(p,'span',r.migration,'mono');
  for(const i of r.issues){
    const box=add(p,'div',undefined,'callout '+r.status);
    add(box,'strong',i.path+' · line '+i.line);
    add(box,'p',i.message);
  }
  if(!r.issues.length)add(p,'p',r.scenario==='baseline'?'The original data and schema survived without an application write.':'The rollback preserved the expected records after the write.','callout');
  if(demonstration && r.probe){
    const twin=rows.find(x=>x.status!==r.status&&JSON.stringify(x.probe)===JSON.stringify(r.probe));
    if(twin){
      const b=add(p,'button',twin.status==='pass'?'Compare repaired rollback →':'← See original failure','primary');
      b.onclick=()=>{filter='All';$('query').value='';selected=twin;refresh();$('list').querySelector('[aria-pressed=true]').scrollIntoView({block:'nearest'});$('details').querySelector('.primary').focus({preventScroll:true})};
      add(p,'h3','Generated write');add(p,'pre',demonstration);
    }
  }
  if(Object.keys(r.rows).length){
    add(p,'h3','Data across the rollback');
    const t=add(add(p,'div',undefined,'table'),'table'), tr=add(add(t,'thead'),'tr');
    for(const name of ['Table','Before','After','Missing','Unexpected'])add(tr,'th',name);
    const body=add(t,'tbody');
    for(const [name,n] of Object.entries(r.rows)){
      const row=add(body,'tr');add(row,'td',name);
      for(const k of ['before','after','removed','added'])add(row,'td',n[k],k==='removed'||k==='added'?n[k]?'bad':'':'');
    }
    if(r.issues.some(i=>i.code==='row_change'))add(p,'p','A changed record appears once as missing and once as unexpected. The table can keep the same row count.','footnote');
  }
  const c=r.coverage;
  if(c){add(p,'h3','Probe coverage for this migration');add(p,'small',c.tested+' tested · '+c.rejected+' rejected · '+c.unchanged+' unchanged · '+(c.planned-c.attempted)+' untried'+(c.stop?' ('+c.stop+')':''))}
}
$('query').oninput=refresh;$('print').onclick=()=>window.print();refresh();
</script></body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path("."))
    examples = parser.add_mutually_exclusive_group()
    examples.add_argument("--demo", action="store_true", help="Compare a lost ticket edit and its repair.")
    examples.add_argument("--warehouse-demo", action="store_true",
                          help="Compare two warehouses sharing a product identifier.")
    examples.add_argument("--middle-demo", action="store_true",
                          help="Find a lost reservation between two passing warehouse keys.")
    parser.add_argument("--sqlite", action="store_true", help="Force SQLite detection.")
    parser.add_argument("--output", type=Path, default=Path(".witness/report.html"))
    args = parser.parse_args()
    try:
        if args.output.suffix.lower() != ".html":
            raise rw.Problem("Choose an HTML output filename.")
        if args.demo or args.warehouse_demo or args.middle_demo:
            results, statement = demo(warehouse=args.warehouse_demo, middle=args.middle_demo)
        else:
            results, statement = rw.check(args.root, force=args.sqlite, probe=True), None
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(render(results, statement))
        print(f"Report saved to {args.output.resolve()}")
        return 0 if statement else max((rw.EXIT[r["status"]] for r in results), default=0)
    except FileExistsError:
        print("Report exists. Choose a new --output filename.", file=sys.stderr)
    except (rw.Problem, OSError, UnicodeError, ValueError) as exc:
        print(rw.safe(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
