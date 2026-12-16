"""A portable data-derived map and ride/transfer inspector."""
import json


def write_inspector(path, result, coordinates, names):
    data = json.dumps({"result": result, "coordinates": coordinates, "names": names},
                      separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    path.write_text(HTML.replace("__DATA__", data), encoding="utf-8")


HTML = r"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Subway Challenge · Itinerary inspector</title>
<style>
:root{color-scheme:dark;font:16px system-ui;color:#e0e9ef;background:#11202b}
body{max-width:1250px;margin:36px auto;padding:0 22px} h1{margin-bottom:5px}
p{color:#bacbd6} main{display:grid;grid-template-columns:1fr 1.1fr;gap:20px}
section{background:#182b39;border:1px solid #355065;border-radius:10px;padding:16px;min-width:0}
canvas{display:block;width:100%;height:480px;background:#10212d;border-radius:8px}
select,button{font:inherit;background:#213f51;color:inherit;border:1px solid #55788d;border-radius:5px;padding:6px}
button{cursor:pointer;text-align:left} button[aria-pressed=true]{background:#086969}
.routes{max-height:400px;overflow:auto;display:grid;gap:5px} h2{font-size:1.05rem}
#details{white-space:pre-line;min-height:96px} li{margin:5px 0} small{color:#bacbd6}
@media(max-width:760px){main{grid-template-columns:1fr}canvas{height:380px}}
</style>
<h1>Subway Challenge</h1>
<p id="summary"></p>
<label for="scenario">Itinerary</label>
<select id="scenario"><option value="base">Baseline</option></select>
<p>Choose a ride to inspect its calls and preceding transfer. Lines connect station coordinates in call order.</p>
<main>
<section><canvas id="map" aria-label="Station-coordinate map of the selected itinerary"></canvas>
<p><small>Blue · itinerary &nbsp; Green · selected ride &nbsp; Gold dashes · selected transfer</small></p></section>
<section><h2>Ride sequence</h2><div id="rides" class="routes"></div>
<h2>Selected ride</h2><p id="details"></p></section>
<section><h2>Transfer evidence priorities</h2><ol id="priority"></ol></section>
</main>
<script id="dataset" type="application/json">__DATA__</script>
<script>
const {result,coordinates,names} = JSON.parse(document.getElementById('dataset').textContent);
const get = id => document.getElementById(id);
const scenario = get('scenario'), canvas = get('map'), ctx = canvas.getContext('2d');
let itinerary, selected = 0;
if (result.iteration) scenario.add(new Option('Targeted reconstruction', 'iteration'));
const points = Object.values(coordinates).filter(Boolean);
const longitude = points.map(p => p[0]), latitude = points.map(p => p[1]);
const west = Math.min(...longitude), south = Math.min(...latitude);
const dx = (Math.max(...longitude)-west)*.76, dy = Math.max(...latitude)-south;
const station = key => (names[key] || key) + ' (' + key + ')';
const clock = seconds => {
  const m = Math.floor(seconds/60), d = Math.floor(m/1440);
  return (d ? '+'+d+'d ' : '') + [Math.floor(m/60)%24,m%60].map(n => String(n).padStart(2,'0')).join(':');
};
function draw(){
  const w = canvas.clientWidth, h = canvas.clientHeight, pixel = window.devicePixelRatio || 1;
  canvas.width = w * pixel; canvas.height = h * pixel; ctx.scale(pixel,pixel);
  const scale = Math.min((w-36)/(dx || .001),(h-36)/(dy || .001));
  function point([lon,lat]){
    return [(w-dx*scale)/2+(lon-west)*.76*scale, (h+dy*scale)/2-(lat-south)*scale];
  }
  function line(keys, color, width, dashed=false){
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dashed ? [5,4] : []);
    ctx.beginPath(); let active = false;
    for(const key of keys){
      const coords = coordinates[key];
      if(!coords){active=false;continue;}
      const [x,y] = point(coords);
      if(active) ctx.lineTo(x,y); else ctx.moveTo(x,y);
      active=true;
    }
    ctx.stroke();
  }
  for(const leg of itinerary.legs) line(leg.calls,'#629ed0',1.4);
  const leg = itinerary.legs[selected];
  if(!leg) return;
  line(leg.calls,'#74ebc8',4);
  if(leg.transfer) line([leg.transfer.from,leg.transfer.to],'#ffd081',3,true);
  for(const key of new Set(leg.calls)){
    if(!coordinates[key]) continue;
    const [x,y]=point(coordinates[key]); ctx.fillStyle='#d2fff2';
    ctx.beginPath(); ctx.arc(x,y,3,0,Math.PI*2); ctx.fill();
  }
}
function render(){
  const variant = scenario.value === 'iteration' ? result.iteration : null;
  itinerary = variant ? variant.itinerary : result.baseline;
  const stress = variant ? variant.stochastic : result.stochastic;
  get('summary').textContent = result.metadata.days.join(' to ') + ' · ' +
    itinerary.visited + '/' + itinerary.required + ' stations · ' + itinerary.legs.length +
    ' rides · ' + Math.round((itinerary.elapsedS || 0)/60) + ' min · ' + stress.completed + '/' +
    stress.trials + ' stress trials completed';
  get('rides').replaceChildren(...itinerary.legs.map((leg,i) => {
    const button = document.createElement('button');
    button.textContent = clock(leg.depart) + ' · ' + leg.route + ' · ' +
      station(leg.from) + ' → ' + station(leg.to);
    button.setAttribute('aria-pressed', i===selected);
    button.onclick=()=>{selected=i;render();get('rides').children[i].focus({preventScroll:true});};
    return button;
  }));
  const leg = itinerary.legs[selected];
  const t = leg?.transfer;
  get('details').textContent = leg ? 'Arrive ' + clock(leg.arrive) + ' · ' + leg.new.length +
    ' first visits\n' + leg.calls.map(station).join(' → ') +
    (t ? '\nTransfer from ' + station(t.from) + ': ' + t.movement.source.replaceAll('_',' ') +
      ' · ' + Math.round(t.timeS) + ' s model time · ' + Math.round(t.marginS) +
      ' s spare\nFare events: ' + (t.movement.gates.join(', ') ||
      (t.movement.source.includes('unknown_fare') ? 'unresolved' : 'none along modeled path')) : '') :
    'No rides found';
  draw();
}
get('priority').replaceChildren(...result.priority.slice(0,12).map(row=>{
  const li=document.createElement('li');
  li.textContent=station(row.from)+' → '+station(row.to)+' · '+row.rangeS.map(Math.round).join('–')+
    ' s · score '+Math.round(row.score)+(row.streetCandidate ? ' · mapped portal candidate' : '');
  return li;
}));
scenario.onchange=()=>{selected=0;render();};
window.addEventListener('resize',draw);
render();
</script>
</html>
"""
