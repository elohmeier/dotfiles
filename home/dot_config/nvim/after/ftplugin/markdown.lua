local function png_at_cursor()
  local buf = vim.api.nvim_get_current_buf()
  local parser = vim.treesitter.get_parser(buf, "markdown")
  if not parser then
    return
  end
  local row = vim.api.nvim_win_get_cursor(0)[1] - 1
  local query = vim.treesitter.query.parse("markdown_inline", "(image (link_destination) @path)")
  parser:parse(true)
  local inline = parser:children().markdown_inline
  for _, tree in ipairs(inline and inline:trees() or {}) do
    for _, node in query:iter_captures(tree:root(), buf, row, row + 1) do
      local path = vim.uri.decode(vim.treesitter.get_node_text(node, buf):gsub("^<(.*)>$", "%1"))
      if not path:match("^[%a][%w+.-]*:") and not vim.startswith(path, "//") then
        if not vim.startswith(path, "/") then
          path = vim.fs.joinpath(vim.fn.expand("%:p:h"), path)
        end
        local stat = vim.uv.fs_stat(path)
        if stat and stat.type == "file" then
          local ok, png = pcall(vim.fn.readblob, path)
          if ok and vim.startswith(png, "\137PNG\r\n\26\n") then
            return png
          end
        end
      end
    end
  end
end

vim.api.nvim_buf_create_user_command(0, "PreviewImage", function()
  local image = vim.ui.img
  if not image then
    vim.notify("Image preview requires Neovim 0.13 or later", vim.log.levels.WARN)
    return
  end
  local png = png_at_cursor()
  if not png then
    vim.notify("No readable local PNG on this line", vim.log.levels.WARN)
    return
  end
  if not image._supported() then
    vim.notify("Image preview requires a terminal with Kitty graphics support", vim.log.levels.WARN)
    return
  end

  local rows = vim.o.lines - vim.o.cmdheight
  local width, height = math.min(100, vim.o.columns - 2), math.min(24, rows - 2)
  if width < 1 or height < 1 then
    vim.notify("Terminal is too small to preview an image", vim.log.levels.WARN)
    return
  end
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  local win = vim.api.nvim_open_win(buf, true, {
    relative = "editor",
    row = math.floor((rows - height - 2) / 2),
    col = math.floor((vim.o.columns - width - 2) / 2),
    width = width,
    height = height,
    style = "minimal",
    border = "single",
  })

  -- The terminal image is positioned in screen cells after the float is drawn.
  vim.cmd.redraw()
  local position = vim.fn.screenpos(win, 1, 1)
  local id = image.set(png, { row = position.row, col = position.col, width = width, height = height })
  vim.api.nvim_create_autocmd("WinClosed", {
    pattern = tostring(win),
    once = true,
    callback = function()
      image.del(id)
    end,
  })
  vim.api.nvim_create_autocmd({ "BufLeave", "WinLeave", "VimResized" }, {
    buffer = buf,
    callback = vim.schedule_wrap(function()
      if vim.api.nvim_win_is_valid(win) then
        vim.api.nvim_win_close(win, true)
      end
    end),
  })
  for _, key in ipairs({ "q", "<Esc>" }) do
    vim.keymap.set("n", key, vim.cmd.close, { buffer = buf, desc = "Close Image Preview" })
  end
end, { desc = "Preview a Local Markdown PNG" })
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
