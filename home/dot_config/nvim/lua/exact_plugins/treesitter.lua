local ts = vim.treesitter

for lang, filetypes in pairs({
  bash = { "sh" },
  git_config = { "gitconfig" },
  git_rebase = { "gitrebase" },
  javascript = { "javascriptreact", "ecma", "ecmascript", "jsx", "js" },
  json = { "jsonc" },
  make = { "automake" },
  markdown = { "pandoc" },
  python = { "py", "gyp" },
  terraform = { "terraform-vars" },
  typescript = { "ts" },
  typst = { "typ" },
  xml = { "xsd", "xslt", "svg", "confluence" },
}) do
  ts.language.register(lang, filetypes)
end

vim.api.nvim_create_autocmd("FileType", {
  group = vim.api.nvim_create_augroup("config.treesitter", { clear = true }),
  callback = function(ev)
    local lang = ts.language.get_lang(ev.match)
    if not lang or #ts.query.get_files(lang, "highlights") == 0 or not pcall(ts.start, ev.buf, lang) then
      return
    end
    if lang == "nix" or lang == "svelte" then
      vim.bo[ev.buf].indentexpr = "v:lua.require'config.treesitter_indent'.get_indent(v:lnum)"
      local undo = vim.b[ev.buf].undo_indent
      vim.b[ev.buf].undo_indent = (undo and undo .. " | " or "") .. "setlocal indentexpr<"
    end
  end,
})
