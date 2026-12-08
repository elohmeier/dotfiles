local config = vim.fn.stdpath("config")
local runtime = vim.env.VIMRUNTIME
local prefix = vim.fn.resolve(vim.fs.dirname(vim.fs.dirname(vim.fs.dirname(runtime))))
local paths = { config, runtime }
for _, path in ipairs(vim.opt.runtimepath:get()) do
  local relative = vim.fs.relpath(prefix, vim.fn.resolve(path))
  if relative and relative:match("^lib[^/]*/.*nvim$") then
    paths[#paths + 1] = path
  end
end
vim.opt.runtimepath = paths
vim.opt.packpath = { runtime }

local provisioned = require("config.runtime")
if provisioned.has_packages then
  vim.opt.packpath:append(provisioned.packages)
end
if vim.uv.fs_stat(provisioned.bundle .. "/parser") then
  paths[#paths + 1] = provisioned.bundle
end
paths[#paths + 1] = config .. "/after"
vim.opt.runtimepath = paths

vim.g.mapleader = " "
vim.g.maplocalleader = "\\"

require("config.options")
require("config.keymaps")
require("config.explorer")
require("config.autocmds")
require("config.clipboard")
require("plugins")
require("config.lsp")
require("config.start")
require("config.sessions")
