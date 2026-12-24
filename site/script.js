const scenarios = {
  routine: {
    request: '“Where is order #4821?”',
    input: 'Structured ID found',
    fit: 'Known ask · valid slots',
    fitTag: 'MATCH',
    route: 'Verified flow',
    description: 'Lookup → gate → answer',
    routeTag: 'FLOW',
    decision: 'Use the checked path',
    symbol: '↗'
  },
  exception: {
    request: '“My delivery address changed after dispatch. What can you do?”',
    input: 'Exception needs judgement',
    fit: 'No verified flow matches',
    fitTag: 'NO MATCH',
    route: 'Agent fallback',
    description: 'Agent → gate → tools',
    routeTag: 'AGENT',
    decision: 'Keep the agent in control',
    symbol: '↗'
  }
};

const consoleElement = document.querySelector('.demo-console');
const buttons = [...document.querySelectorAll('.scenario-button')];

function showScenario(key) {
  const scenario = scenarios[key];
  if (!scenario || !consoleElement) return;
  document.getElementById('request-text').textContent = scenario.request;
  document.querySelector('.rail-input small').textContent = scenario.input;
  document.getElementById('fit-text').textContent = scenario.fit;
  document.getElementById('fit-tag').textContent = scenario.fitTag;
  document.getElementById('route-title').textContent = scenario.route;
  document.getElementById('route-description').textContent = scenario.description;
  document.getElementById('route-tag').textContent = scenario.routeTag;
  document.getElementById('decision-text').textContent = scenario.decision;
  document.getElementById('decision-symbol').textContent = scenario.symbol;
  consoleElement.classList.toggle('is-exception', key === 'exception');
  buttons.forEach(button => {
    const selected = button.dataset.scenario === key;
    button.classList.toggle('is-selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  });
}

buttons.forEach(button => button.addEventListener('click', () => showScenario(button.dataset.scenario)));
document.getElementById('year').textContent = String(new Date().getFullYear());
