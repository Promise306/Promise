import { expect, test } from '@playwright/test'

test('玩家可以推荐陪玩和查询本人订单，切换身份后可以查询运营指标', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: '找个无畏契约搭子' }).click()
  await expect(page.locator('.companion')).toHaveCount(3)
  await expect(page.getByText('已路由 · 陪玩推荐')).toBeVisible()

  const question = page.getByRole('textbox', { name: '输入问题' })
  await question.fill('查询我的订单 DQ-1001')
  await question.press('Enter')
  await expect(page.locator('.order-card')).toContainText('已确认')

  await page.getByRole('button', { name: /运营管理员/ }).click()
  await expect(page.locator('.order-card')).toHaveCount(0)
  await page.getByRole('button', { name: '查看近一周数据' }).click()
  await expect(page.locator('.metrics')).toContainText('订单量')
  await expect(page.locator('.metrics')).toContainText('已完成订单金额')
  await expect(page.getByText('已路由 · 运营分析')).toBeVisible()
})

test('窄屏下可查询订单和重置会话', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '今晚，找个搭子。' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await page.getByRole('button', { name: '查我的陪玩订单' }).click()
  await expect(page.locator('.order-card')).toContainText('DQ-1001')
  await page.getByRole('button', { name: '新会话' }).click()
  await expect(page.getByRole('button', { name: '查我的陪玩订单' })).toBeEnabled()
})

test('本人消费、陪玩资料及多意图澄清', async ({ page }) => {
  await page.goto('/')
  const question = page.getByRole('textbox', { name: '输入问题' })
  for (const [message, target] of [
    ['我的历史消费', 'spending_history'],
    ['小满的资料', 'companion_detail'],
    ['查订单 DQ-1001，再推荐陪玩', '需求澄清'],
  ]) {
    await question.fill(message)
    await question.press('Enter')
    await expect(page.locator('.exchange').last().locator('.trace')).toContainText(target)
    await expect(page.locator('.exchange').last().locator('.reply')).toBeVisible()
  }
  await expect(page.locator('.metrics')).toContainText('消费合计')
  await expect(page.locator('.exchange').nth(1).locator('.result-card')).toContainText('超凡 2')
  await expect(page.locator('.exchange').last().locator('.result-card')).toHaveCount(0)
})
