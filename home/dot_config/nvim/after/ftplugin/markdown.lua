vim.api.nvim_buf_create_user_command(0, "PreviewImage", function()
  local buf = vim.api.nvim_get_current_buf()
  local parser = vim.treesitter.get_parser(buf, "markdown")
  if not parser then
    return
  end
  local cursor = vim.api.nvim_win_get_cursor(0)
  local row = cursor[1] - 1
  local query = vim.treesitter.query.parse("markdown_inline", "(image (link_destination) @path)")
  parser:parse(true)
  local inline = parser:children().markdown_inline
  if inline then
    for _, tree in ipairs(inline:trees()) do
      for _, node in query:iter_captures(tree:root(), buf, row, row + 1) do
        local path = vim.uri_decode(vim.treesitter.get_node_text(node, buf):gsub("^<(.*)>$", "%1"))
        if not path:match("^[%a][%w+.-]*:") and not vim.startswith(path, "//") then
          if not vim.startswith(path, "/") then
            path = vim.fs.joinpath(vim.fn.expand("%:p:h"), path)
          end
          if vim.uv.fs_stat(path) then
            vim.ui.open(path)
            return
          end
        end
      end
    end
  end
  vim.notify("No local Markdown image on this line", vim.log.levels.WARN)
end, { desc = "Open a Local Markdown Image" })
vim.b.undo_ftplugin = (vim.b.undo_ftplugin or "") .. "|delcommand -buffer PreviewImage"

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
