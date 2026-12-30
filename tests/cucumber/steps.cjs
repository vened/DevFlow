const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const { join, resolve } = require('node:path')
const { After, Given, Then, When } = require('@cucumber/cucumber')

const root = resolve(__dirname, '../..')
const python = join(root, '.venv/bin/python')
const scripts = resolve(process.env.DEVFLOW_SCRIPTS || join(root, 'plugins/devflow/skills/planning/scripts'))
const cucumber = join(__dirname, 'node_modules/.bin/cucumber-js')
const task = 'docs/tasks/1-numbers'
const feature = 'docs/behavior/numbers.feature'

const plan = `<!-- devflow:plan-v3 -->
# План — Числа
## Статус
ready
## Цель и границы
Проверить знак числа.
## Контекст
Учебный проект без Git.
## Требования и приёмка
- [ ] C1 · R1 · F1 — [S1] Положительные числа больше нуля.
- [ ] C2 · R2 · F1 — [S2] Отрицательные числа меньше нуля.
## Поведение
- R1 · основной S1 · без отказов · Проверяется знак положительных чисел.
- R2 · основной S2 · без отказов · Проверяется знак отрицательных чисел.
## Фазы
### F1. Знак числа
- [ ] F1 выполнена.
- Основание — R1, R2
- Зависимости — нет
- Работа — Сравнить числа с нулём.
- Критерий готовности — Знак определён верно.
- Обязательная проверка — Проверить оба знака.
## Финальные проверки
- [ ] По C1 — Подтвердить положительный знак.
`

const first = `Scenario: Positive
    Then 1 is positive`
const outline = `Scenario Outline: Positive <n>
    Then <n> is positive
    Examples:
      | n |
      | 1 |
      | 2 |`

// Независимый след запуска и фактически исполненных примеров, вне входов проверки.
function writeSteps(dir, status = 'passed') {
  fs.writeFileSync(join(dir, 'steps.cjs'), `
const { Then } = require(${JSON.stringify(require.resolve('@cucumber/cucumber'))})
const assert = require('node:assert/strict')
const trace = value => require('node:fs').appendFileSync('executed', value + '\\n')
trace('start')
const status = ${JSON.stringify(status)}
if (status !== 'undefined') {
  Then('{int} is positive', n => {
    trace(n)
    if (status === 'failed') assert.fail('Expected failure')
    if (status === 'skipped' || status === 'pending') return status
    assert.ok(n > 0)
  })
}
if (status === 'ambiguous') Then('1 is positive', () => {})
Then('{int} is negative', n => {
  trace(n)
  assert.ok(n < 0)
})
`)
}

function cli(dir, script, args, expectedCode = 0) {
  const result = spawnSync(python, ['-B', join(scripts, script), task + '/plan.md', '--json', ...args],
    { cwd: dir, encoding: 'utf8', timeout: 30000 })
  if (result.error) throw result.error
  assert.equal(result.status, expectedCode, `${script}: ${result.stderr}${result.stdout}`)
  return JSON.parse(result.stdout)
}

function project(world, scenario, connected = true) {
  const dir = fs.mkdtempSync(join(tmpdir(), 'devflow-cucumber-'))
  world.dir = dir
  fs.mkdirSync(join(dir, task), { recursive: true })
  fs.mkdirSync(join(dir, 'docs/behavior'))
  fs.writeFileSync(join(dir, task, 'plan.md'), plan)
  fs.writeFileSync(join(dir, task, 'what_done.md'), '# Журнал выполнения\n')
  fs.writeFileSync(join(dir, feature), `Feature: Numbers
  @S1
  ${scenario}

  @S2
  Scenario: Negative
    Then -1 is negative
`)
  if (connected) {
    writeSteps(dir)
    fs.writeFileSync(join(dir, 'docs/behavior/cucumber.json'), '{"inputs":["steps.cjs"]}\n')
  }
  cli(dir, 'validate-plan.py', ['--init-scope', '--source', 'Numbers v1'])
}

After(function () {
  if (this.dir) fs.rmSync(this.dir, { recursive: true, force: true })
})

Given('проект подключён к Cucumber и два критерия связаны с разными сценариями', function () {
  project(this, first)
})

Given('к критерию подключён шаблон с двумя строками примеров', function () {
  project(this, outline)
})

Given('проект использует Gherkin без подключения Cucumber', function () {
  project(this, first, false)
})

function command(...filters) {
  return [cucumber, '--require', 'steps.cjs', feature, ...filters, '--format', 'message']
}

function run(dir, criteria, argv, expectedCode) {
  const flags = criteria.flatMap(id => ['--criterion', id])
  return cli(dir, 'run-check.py', [...flags, '--tests', 'cucumber', '--', ...argv], expectedCode)
}

function executed(dir) {
  return fs.readFileSync(join(dir, 'executed'), 'utf8').trim().split('\n')
}

function markDone(dir) {
  fs.writeFileSync(join(dir, task, 'plan.md'), plan.replace('ready', 'done').replaceAll('[ ]', '[x]'))
}

function accept(dir) {
  const report = cli(dir, 'validate-plan.py', ['--require-scope', '--brief', '--complete'])
  assert.equal(report.complete, true)
  assert.equal(report.coverage.confirmed, 2)
  return report.runs
}

When('оба сценария проходят за один запуск', function () {
  run(this.dir, ['C1', 'C2'], command(), 0)
  assert.deepEqual(executed(this.dir), ['start', '1', '-1'])
})

Then('по каждому критерию виден успех его сценария', function () {
  markDone(this.dir)
  const { C1, C2 } = accept(this.dir)
  assert.deepEqual(C1.tests.scenarios, { S1: 'passed' })
  assert.deepEqual(C2.tests.scenarios, { S2: 'passed' })
  assert.equal(C1.status, 'pass')
  assert.equal(C2.status, 'pass')
})

Then('повторная приёмка не запускает команду', function () {
  const journal = join(this.dir, task, 'what_done.md')
  const before = fs.readFileSync(journal, 'utf8')
  accept(this.dir)
  assert.equal(fs.readFileSync(journal, 'utf8'), before)
  assert.deepEqual(executed(this.dir), ['start', '1', '-1'])
})

When('шаг первого сценария получает статус «{word}»', function (status) {
  writeSteps(this.dir, status)
  const result = run(this.dir, ['C1'], command('--tags', '@S1'), 1)
  assert.equal(result.exit_code, status === 'skipped' ? 0 : 1)
  this.expected = status
})

When('вместо первого сценария запущен только второй', function () {
  const result = run(this.dir, ['C1'], command('--tags', '@S2'), 1)
  assert.equal(result.exit_code, 0)
  assert.deepEqual(executed(this.dir), ['start', '-1'])
  this.expected = 'missing'
})

When('проходит только первая строка', function () {
  const result = run(this.dir, ['C1'], command('--name', '^Positive 1$'), 1)
  assert.equal(result.exit_code, 0)
  assert.deepEqual(executed(this.dir), ['start', '1'])
  this.expected = 'missing'
})

When('команда завершилась с кодом ноль без отчёта Cucumber', function () {
  const result = run(this.dir, ['C1'], [python, '-B', '-c', 'pass'], 1)
  assert.equal(result.exit_code, 0)
  assert.equal(result.stdout.bytes, 0)
  this.expected = 'invalid'
})

function manual(dir) {
  fs.appendFileSync(join(dir, task, 'what_done.md'),
    '- Доказательство C1 · R1 · F1 · v1 · pass — Проверен S1 → 1 больше нуля.\n')
}

When('первый критерий отмечен вручную без запуска', function () {
  manual(this.dir)
  this.issue = 'run_required'
})

When('меняется файл реализации шагов', function () {
  const { runs } = cli(this.dir, 'validate-plan.py', ['--require-scope', '--brief'])
  assert.equal(runs.C1.status, 'pass')
  writeSteps(this.dir, 'failed')
  this.issue = 'stale_run'
})

Then('приёмка первого критерия не проходит', function () {
  fs.writeFileSync(join(this.dir, task, 'plan.md'), plan.replace('[ ] C1', '[x] C1'))
  const report = cli(this.dir, 'validate-plan.py', ['--require-scope', '--brief'], 1)
  assert.equal(report.coverage.confirmed, 0)
  assert.deepEqual(report.issues.map(issue => issue.code), [this.issue || 'missing_evidence'])
  if (this.expected) assert.equal(report.runs.C1.tests.scenarios.S1, this.expected)
  if (this.issue === 'run_required') assert.deepEqual(report.runs, {})
  if (this.issue === 'stale_run') assert.equal(report.runs.C1.status, 'stale')
})

When('критерий подтверждён ручной проверкой', function () {
  manual(this.dir)
  fs.appendFileSync(join(this.dir, task, 'what_done.md'),
    '- Доказательство C2 · R2 · F1 · v1 · pass — Проверен S2 → -1 меньше нуля.\n')
})

Then('приёмка проходит без запуска Cucumber', function () {
  markDone(this.dir)
  assert.deepEqual(accept(this.dir), {})
})
