local M = {}
local plain = vim.env.NVIM_ICON_STYLE == "unicode"
local fallback = { plain and "·" or "󰈔", "Comment" }
local config = { "", "Special" }
local git = { "", "Special" }
local shell = { "", "String" }
local javascript = { "", "Special" }
local typescript = { "", "Type" }
local filetypes = {
  dockerfile = { "󰡨", "Type" },
  fish = shell,
  gitconfig = git,
  gitignore = git,
  javascript = javascript,
  javascriptreact = javascript,
  json = config,
  jsonc = config,
  lua = { "", "Function" },
  markdown = { "", "Special" },
  python = { "", "Type" },
  rust = { "", "Special" },
  sh = shell,
  template = config,
  toml = config,
  typescript = typescript,
  typescriptreact = typescript,
  yaml = config,
  zsh = shell,
}

local by_name = vim.defaulttable(function(name)
  return filetypes[vim.filetype.match({ filename = name })] or false
end)

function M.file(name, default)
  local icon = not plain and by_name[name]
  if not icon and default ~= false then
    icon = fallback
  end
  if icon then
    return icon[1], icon[2]
  end
end

function M.folder(expanded)
  if plain then
    return expanded and "▾" or "▸"
  end
  return expanded and "󰝰" or "󰉋"
end

function M.has_loaded()
  return true
end

function M.get_icon(name, _, opts)
  return M.file(name, opts ~= nil and opts.default == true)
end

return M
