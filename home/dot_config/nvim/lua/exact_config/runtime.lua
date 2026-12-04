local config = vim.fn.stdpath("config")
local manifest = table.concat(vim.fn.readfile(config .. "/runtime-lock.json"), "\n")
local plugins = table.concat(vim.fn.readfile(config .. "/plugins-lock.json"), "\n")
local root = vim.fn.stdpath("data") .. "/dotfiles-runtime"
local native_id = vim.fn.sha256(manifest)
local bundle = root .. "/" .. native_id
local packages = root .. "/plugins-" .. vim.fn.sha256(plugins .. native_id)
local extension = vim.fn.has("mac") == 1 and ".dylib" or ".so"

return {
  lock = vim.json.decode(manifest),
  plugins = vim.json.decode(plugins),
  root = root,
  bundle = bundle,
  packages = packages,
  has_packages = vim.uv.fs_stat(packages) ~= nil,
  fff = bundle .. "/libfff_nvim" .. extension,
}
