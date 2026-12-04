local runtime = require("config.runtime")
local has_parsers = runtime.has_packages and vim.uv.fs_stat(runtime.bundle .. "/parser")
if has_parsers then
  vim.g.loaded_nvim_treesitter = true
  vim.cmd.packadd("nvim-treesitter")
end

vim.api.nvim_create_autocmd("FileType", {
  group = vim.api.nvim_create_augroup("config.treesitter", { clear = true }),
  callback = function(ev)
    local lang = vim.treesitter.language.get_lang(ev.match)
    if lang and pcall(vim.treesitter.start, ev.buf, lang) and has_parsers and ev.match ~= "yaml" then
      vim.bo[ev.buf].indentexpr = "v:lua.require'nvim-treesitter.indent'.get_indent(v:lnum)"
    end
  end,
})
