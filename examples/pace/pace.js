const sliders = [...document.querySelectorAll('input')];
const show = (id, text) => document.getElementById(id).textContent = text;
function update() {
  const [used, hours, rate] = sliders.map(input => input.valueAsNumber);
  const total = Math.round((used + hours * rate) * 10) / 10;
  const remaining = Math.round((100 - total) * 10) / 10;
  const values = [used + '%', hours + ' h', rate + (rate === 1 ? ' point' : ' points')];
  document.querySelectorAll('output').forEach((out, i) => out.value = values[i]);
  const ring = document.querySelector('.dial').style;
  ring.setProperty('--used', used + '%');
  ring.setProperty('--total', Math.min(100, total) + '%');
  show('amount', used + '%');
  show('result', used === 100 ? 'Already used up' : remaining < 0 ? 'Runs out early' :
    remaining === 0 ? 'Right on pace' : remaining + '% left at reset');
  show('detail', used === 100 ? 'No allowance left this week.' : remaining < 0 ?
    'You’d reach 100% in about ' + Math.round((100 - used) / rate * 10) / 10 + ' h.' :
    'On pace for ' + total + '% used in ' + hours + ' h.');
}
sliders.forEach(input => input.addEventListener('input', update));
document.getElementById('reset').onclick = () => {
  sliders.forEach(input => input.value = input.defaultValue);
  update();
};
update();
