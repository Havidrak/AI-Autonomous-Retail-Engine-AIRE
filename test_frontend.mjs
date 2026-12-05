import assert from 'node:assert/strict'
import test from 'node:test'
import { annualInventoryCost, annualizeWeeklyDemand, economicOrderQuantity, planReplenishment } from '../src/lib/inventoryPlanning.js'
import { escapeCsvValue, parseCsv, parseJson } from '../src/lib/salesUpload.js'

test('EOQ uses yearly demand and picks the cheapest integer near the optimum', () => {
  assert.equal(annualizeWeeklyDemand(70), 3650)
  const eoq = economicOrderQuantity(3650, 20, 5)
  assert.equal(eoq, 171)
  assert.ok(annualInventoryCost(3650, 20, 5, eoq) <= annualInventoryCost(3650, 20, 5, eoq - 1))
  assert.equal(economicOrderQuantity(3650, 20, 0), null)
})

test('reorder triggers at lead-time demand plus safety stock', () => {
  assert.deepEqual(planReplenishment({ weeklyDemand: 70, stock: 50, leadDays: 3 }), {
    safetyStock: 20, reorderPoint: 50, orderUpTo: 120, suggestedOrder: 70, daysUntilStockout: 5,
  })
  assert.equal(planReplenishment({ weeklyDemand: 70, stock: 51, leadDays: 3 }).suggestedOrder, 0)
  assert.equal(planReplenishment({ weeklyDemand: 0, stock: 0, leadDays: 3 }).daysUntilStockout, null)
  assert.equal(planReplenishment({ weeklyDemand: 70, stock: null, leadDays: 3 }), null)
})

test('CSV keeps quoted multiline values, enforces headers, and neutralizes spreadsheet formulas on export', () => {
  const dataset = parseCsv('Date,Product\r\n2025-01-01,"A, ""quoted""\nB"\r\n', 'sales.csv')
  assert.equal(dataset.rows[0].Product, 'A, "quoted"\nB')
  assert.throws(() => parseCsv('Date,Date\n1,2', 'bad.csv'), /unique/i)
  assert.throws(() => parseCsv('Date,__proto__\n1,2', 'bad.csv'), /safe/)
  assert.throws(() => parseCsv('Date,Product\n1,"unterminated', 'bad.csv'), /unclosed/)
  assert.equal(escapeCsvValue(' =1+1'), "' =1+1")
})

test('JSON validates all rows and preserves fields beyond six columns', () => {
  assert.equal(parseJson('[{"a":1,"b":2,"c":3,"d":4,"e":5,"f":6,"g":7}]', 'sales.json').columns.length, 7)
  assert.throws(() => parseJson('[{"a":1},{"a":{"b":1}}]', 'bad.json'), /nested/i)
  assert.throws(() => parseJson('[{"a":1},null]', 'bad.json'), /object/i)
})
