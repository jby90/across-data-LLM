import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const mapFile = path.resolve(import.meta.dirname, '../packages/shared/src/worldMapData.ts')
const src = fs.readFileSync(mapFile, 'utf8')
const lines = src.split(/\r?\n/)

const pathsMatch = lines.find((l) => l.startsWith('export const WORLD_COUNTRY_PATHS'))?.match(/=\s*(\{.*\})\s*$/)
const hubsMatch = lines.find((l) => l.startsWith('export const WORLD_COUNTRY_HUBS'))?.match(/=\s*(\{.*\})\s*$/)
assert.ok(pathsMatch, 'WORLD_COUNTRY_PATHS export not found')
assert.ok(hubsMatch, 'WORLD_COUNTRY_HUBS export not found')

const paths = JSON.parse(pathsMatch[1])
const hubs = JSON.parse(hubsMatch[1])

function parseSubpaths(d) {
  return d
    .split('M')
    .slice(1)
    .map((seg) =>
      [...seg.matchAll(/([0-9.]+),([0-9.]+)/g)].map((m) => [Number(m[1]), Number(m[2])]),
    )
}

function pointInPolygon(px, py, ring) {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]
    const [xj, yj] = ring[j]
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi
    if (intersect) inside = !inside
  }
  return inside
}

let passed = 0
function test(name, fn) {
  fn()
  passed += 1
  console.log(`PASS: ${name}`)
}

test('CN polygon includes mainland, Hainan Island, and Taiwan Island as a single unified path', () => {
  assert.ok(typeof paths.CN === 'string' && paths.CN.length > 2500)
  const subs = parseSubpaths(paths.CN)
  assert.equal(subs.length, 3, `Expected 3 subpaths in CN (Hainan, Mainland, Taiwan), got ${subs.length}`)

  // Taiwan Island center (~121.0E, 23.7N -> x≈791.5, y≈177.7)
  assert.ok(
    subs.some((ring) => pointInPolygon(791.5, 177.7, ring)),
    'Taiwan Island (791.5, 177.7) must be strictly inside CN polygon',
  )
  // Hainan Island center (~109.7E, 19.2N -> x≈761.2, y≈191.6)
  assert.ok(
    subs.some((ring) => pointInPolygon(761.2, 191.6, ring)),
    'Hainan Island (761.2, 191.6) must be strictly inside CN polygon',
  )
  // Mainland center (~105.0E, 35.0N -> x≈748.6, y≈142.8)
  assert.ok(
    subs.some((ring) => pointInPolygon(748.6, 142.8, ring)),
    'Mainland China must be inside CN polygon',
  )
})

test('CN includes Zangnan (藏南) and Aksai Chin (阿克赛钦) and IN does not overlap Zangnan', () => {
  const cnSubs = parseSubpaths(paths.CN)
  const inSubs = parseSubpaths(paths.IN)
  // Zangnan interior (~94.5E, 28.0N -> x≈720.4, y≈164.4)
  assert.ok(
    cnSubs.some((ring) => pointInPolygon(720.4, 164.4, ring)),
    'Zangnan (720.4, 164.4) must be inside CN polygon',
  )
  assert.ok(
    !inSubs.some((ring) => pointInPolygon(720.4, 164.4, ring)),
    'Zangnan (720.4, 164.4) must NOT be inside IN polygon',
  )
  // Aksai Chin interior (~79.0E, 35.0N -> x≈678.7, y≈142.8)
  assert.ok(
    cnSubs.some((ring) => pointInPolygon(678.7, 142.8, ring)),
    'Aksai Chin (678.7, 142.8) must be inside CN polygon',
  )
})

test('No separate standalone TW/HK/MO polygon can detach or render dark over CN', () => {
  assert.equal(paths.TW, undefined, 'TW must never be a separate standalone polygon outside CN')
  assert.equal(paths.HK, undefined, 'HK must not render as an artificial square overlapping CN coast')
  assert.equal(paths.MO, undefined, 'MO must not render as an artificial square overlapping CN coast')
  assert.ok(Array.isArray(hubs.HK) && Array.isArray(hubs.MO), 'HK/MO hub anchors preserved for lookup')
})

test('All 46 covered jurisdictions have valid map hub anchors', () => {
  const covered46 = [
    'AE', 'AR', 'AU', 'BD', 'BE', 'BR', 'CA', 'CN', 'CO', 'DE', 'DZ', 'EG', 'ES', 'EU', 'FR', 'GB',
    'ID', 'IL', 'IN', 'IT', 'JP', 'KG', 'KR', 'KW', 'KZ', 'LB', 'MA', 'MX', 'MY', 'NG', 'NL', 'OM',
    'PE', 'PH', 'PK', 'PL', 'QA', 'RU', 'SA', 'SE', 'SG', 'TH', 'TN', 'TR', 'VN', 'ZA',
  ]
  for (const cc of covered46) {
    assert.ok(Array.isArray(hubs[cc]) && hubs[cc].length === 2, `Missing hub for ${cc}`)
    if (cc !== 'EU') {
      assert.ok(typeof paths[cc] === 'string' && paths[cc].startsWith('M'), `Missing polygon for ${cc}`)
    }
  }
})

console.log(`ALL ${passed} world map integrity tests PASSED.`)
