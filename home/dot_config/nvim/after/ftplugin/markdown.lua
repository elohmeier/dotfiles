if vim.fn.has("mac") == 0 or vim.fn.executable("clipboard-image") == 0 then
  return
end

local function paste_image()
  local path = vim.api.nvim_buf_get_name(0)
  if path == "" or vim.bo.buftype ~= "" or not vim.bo.modifiable then
    vim.notify("Open an editable Markdown file before pasting an image", vim.log.levels.WARN)
    return
  end

  local assets = vim.fs.joinpath(vim.fs.dirname(path), "assets")
  local result = vim.system({ "clipboard-image", assets }, { text = true }):wait()
  if result.code ~= 0 then
    vim.notify(vim.trim(result.stderr), vim.log.levels.WARN)
    return
  end

  vim.api.nvim_put({ "![](assets/" .. vim.trim(result.stdout) .. ")" }, "l", true, true)
end

vim.api.nvim_buf_create_user_command(0, "PasteImage", paste_image, { desc = "Paste Clipboard Image" })
vim.b.undo_ftplugin = vim.b.undo_ftplugin .. "|delcommand -buffer PasteImage"
for _, key in ipairs({ "<D-v>", "<F12>" }) do
  vim.keymap.set({ "n", "i" }, key, "<cmd>PasteImage<CR>", { buffer = true, desc = "Paste Clipboard Image" })
  vim.b.undo_ftplugin = vim.b.undo_ftplugin .. "|nunmap <buffer> " .. key .. "|iunmap <buffer> " .. key
end
