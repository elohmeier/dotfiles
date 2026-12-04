require("config.surround")
require("config.notebook")

if require("config.runtime").has_packages and vim.fn.executable("magick") == 1 then
  vim.cmd.packadd("image.nvim")
  require("image").setup({
    backend = "kitty",
    integrations = {
      markdown = { enabled = true, download_remote_images = false },
      asciidoc = { download_remote_images = false },
      syslang = { download_remote_images = false },
      neorg = { enabled = false },
      typst = { enabled = false },
    },
    max_width = 100,
    max_height = 12,
    max_height_window_percentage = math.huge,
    max_width_window_percentage = math.huge,
    window_overlap_clear_enabled = false,
  })
end
