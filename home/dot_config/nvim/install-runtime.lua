-- Invoked explicitly by djust install-nvim-plugins and install-nvim-runtime.
local uv = vim.uv
local fs = vim.fs
local script = debug.getinfo(1, "S").source:sub(2)
local config = fs.dirname(vim.fn.fnamemodify(script, ":p"))
vim.opt.runtimepath:prepend(config)
local runtime = require("config.runtime")
local plugins_only = arg[1] == "plugins"
local destination = plugins_only and runtime.packages or runtime.bundle
if uv.fs_stat(destination) then
  print("Already provisioned: " .. destination)
  return
end

local function run(argv, cwd)
  local result = vim.system(argv, { cwd = cwd, text = true }):wait()
  if result.code ~= 0 then
    error(("%s failed (%d)\n%s%s"):format(argv[1], result.code, result.stdout, result.stderr), 0)
  end
  return result.stdout
end

local checksum = vim.fn.executable("sha256sum") == 1 and { "sha256sum" } or { "shasum", "-a", "256" }
local sources = vim.fn.stdpath("cache") .. "/dotfiles-runtime/sources"
local function checked(path, expected)
  return uv.fs_stat(path) and run(vim.list_extend(vim.deepcopy(checksum), { path })):match("^%x+") == expected
end

vim.fn.mkdir(runtime.root, "p", 448)
vim.fn.mkdir(sources, "p", 448)
local stage = assert(uv.fs_mkdtemp(runtime.root .. "/.build-XXXXXX"))
local output = stage .. "/runtime"

local function fetch(artifact)
  local cached = sources .. "/" .. artifact.sha256
  if not checked(cached, artifact.sha256) then
    local fd, download = uv.fs_mkstemp(sources .. "/.download-XXXXXX")
    assert(fd, download)
    assert(uv.fs_close(fd))
    local ok, err = pcall(function()
      run({
        "curl",
        "--fail",
        "--silent",
        "--show-error",
        "--location",
        "--retry",
        "4",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--output",
        download,
        artifact.url,
      })
      assert(checked(download, artifact.sha256), "Checksum mismatch for " .. artifact.url)
      assert(uv.fs_rename(download, cached))
    end)
    if not ok then
      uv.fs_unlink(download)
      error(err, 0)
    end
  end
  return cached
end

local function extract(artifact, dir)
  vim.fn.mkdir(dir, "p", 448)
  run({ "tar", "-xzf", fetch(artifact), "--strip-components=1", "-C", dir })
end

local function install_plugins()
  local packages = output .. "/pack/dotfiles/opt"
  local names = vim.tbl_keys(runtime.plugins)
  table.sort(names)
  for _, name in ipairs(names) do
    print("Installing pinned GitHub package: " .. name)
    extract(runtime.plugins[name], fs.joinpath(packages, name))
  end
  local release = fs.joinpath(packages, "fff.nvim/target/release")
  vim.fn.mkdir(release, "p", 448)
  assert(uv.fs_symlink(runtime.fff, fs.joinpath(release, fs.basename(runtime.fff))))
end

local function install_native()
  vim.fn.mkdir(output .. "/parser", "p", 448)
  vim.fn.mkdir(output .. "/dprint", "p", 448)
  local extracted = {}
  local languages = vim.tbl_keys(runtime.lock.parsers)
  table.sort(languages)
  for _, language in ipairs(languages) do
    local parser = runtime.lock.parsers[language]
    local dir = stage .. "/" .. parser.sha256
    if not extracted[dir] then
      extract(parser, dir)
      extracted[dir] = true
    end
    print("Building Tree-sitter parser: " .. language)
    local target = output .. "/parser/" .. language .. ".so"
    run({ "tree-sitter", "build", "-o", target }, parser.location and fs.joinpath(dir, parser.location) or dir)
    assert(vim.treesitter.language.add(language, { path = target }), "Invalid Tree-sitter parser: " .. language)
  end

  for _, plugin in ipairs(runtime.lock.dprint) do
    assert(uv.fs_copyfile(fetch(plugin), output .. "/dprint/" .. fs.basename(plugin.url)))
  end

  print("Building the FFF native library")
  local fff = runtime.lock.fff
  local project = stage .. "/fff"
  local target = stage .. "/cargo"
  extract(fff, project)
  if vim.system({ "rustup", "run", fff.toolchain, "rustc", "--version" }):wait().code ~= 0 then
    run({ "rustup", "toolchain", "install", fff.toolchain, "--profile", "minimal" })
  end
  run({ "rustup", "run", fff.toolchain, "cargo", "fetch", "--locked" }, project)
  run({
    "rustup",
    "run",
    fff.toolchain,
    "cargo",
    "build",
    "--frozen",
    "--release",
    "--lib",
    "-p",
    "fff-nvim",
    "--target-dir",
    target,
  }, project)

  local library = fs.basename(runtime.fff)
  assert(uv.fs_copyfile(target .. "/release/" .. library, output .. "/" .. library))
  assert(package.loadlib(output .. "/" .. library, "luaopen_fff_nvim"))
end

local ok, err = pcall(function()
  if plugins_only then
    install_plugins()
  else
    install_native()
  end
  local installed, rename_error = uv.fs_rename(output, destination)
  assert(installed or uv.fs_stat(destination), rename_error)
end)
vim.fn.delete(stage, "rf")
assert(ok, err)
print("Provisioned: " .. destination)
