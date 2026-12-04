require("plugins.colorscheme")
vim.cmd.packadd("nvim.undotree")
vim.cmd.packadd("nvim.difftool")
vim.keymap.set("n", "<leader>su", "<cmd>Undotree<cr>", { desc = "Undo Tree" })

require("plugins.treesitter")
require("plugins.editing")
require("plugins.git")
if require("config.runtime").has_packages then
  require("plugins.navigation")
  require("plugins.formatting")
end
