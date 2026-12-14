export function canvasNodeButton(page, label) {
  const toolbar = page.getByRole("toolbar", { name: /^(Canvas creation tools|画布创作工具)$/ });
  return toolbar.getByRole("button", { name: `Add ${label}`, exact: true })
    .or(toolbar.getByRole("button", { name: `添加${label}`, exact: true }));
}

export async function addCanvasNode(page, label) {
  await canvasNodeButton(page, label).click();
}

export async function collapseCanvasAssistant(page) {
  await page.getByRole("button", { name: /^(收起 AI 对话|Collapse AI chat)$/ }).click();
  await page.locator("#canvas-assistant").waitFor({ state: "hidden" });
}
