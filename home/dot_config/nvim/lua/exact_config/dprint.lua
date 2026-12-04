local runtime = require("config.runtime")
local plugin_dir = runtime.bundle .. "/dprint"
local plugins = vim.tbl_map(function(plugin)
  return plugin_dir .. "/" .. vim.fs.basename(plugin.url)
end, runtime.lock.dprint)
local fallback = vim.fn.stdpath("config") .. "/dprint-defaults.json"
local names = { "dprint.json", ".dprint.json", "dprint.jsonc", ".dprint.jsonc" }
local P, S, Cs = vim.lpeg.P, vim.lpeg.S, vim.lpeg.Cs
local quoted = P('"') * (P("\\") * P(1) + (1 - S('"\\'))) ^ 0 * '"'
local comment = P("//") * (1 - S("\r\n")) ^ 0 + P("/*") * (1 - P("*/")) ^ 0 * "*/"
local trivia = (S(" \t\r\n") + comment) ^ 0
local jsonc = Cs((quoted + comment / " " + (P(",") * #(trivia * S("]}"))) / "" + P(1)) ^ 0)

local function standalone(path)
  local text = table.concat(vim.fn.readfile(path), "\n")
  local ok, settings = pcall(vim.json.decode, jsonc:match(text))
  -- The installed dprint versions can fetch remote config through extends.
  return ok and type(settings) == "table" and settings.extends == nil
end

return {
  command = "dprint",
  condition = function()
    return vim.iter(plugins):all(function(path)
      return vim.uv.fs_stat(path) ~= nil
    end)
  end,
  args = function(_, ctx)
    local config = fallback
    local root = vim.fs.root(ctx.dirname, names)
    if root then
      for _, name in ipairs(names) do
        local path = vim.fs.joinpath(root, name)
        if vim.fn.filereadable(path) == 1 then
          if standalone(path) then
            config = path
          end
          break
        end
      end
    end
    return vim.list_extend(
      { "fmt", "--stdin", "$FILENAME", "--config", config, "--config-discovery=false", "--plugins" },
      plugins
    )
  end,
  env = { DPRINT_AUTO_INSTALL = "0", DPRINT_ALLOWED_HOSTS = "offline.invalid" },
}
