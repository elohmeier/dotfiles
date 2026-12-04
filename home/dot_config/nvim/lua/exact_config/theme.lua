return function(name, family, background)
  vim.opt.background = background
  vim.cmd.highlight("clear")
  vim.g.colors_name = name

  local theme = require("config." .. family)
  local light = background == "light"
  for _, group in ipairs(theme.highlights) do
    local style = light and group[3] or group[2]
    if type(style) == "string" then
      style = { link = style }
    end
    for highlight in group[1]:gmatch("%S+") do
      vim.api.nvim_set_hl(0, highlight, style)
    end
  end
  for i, color in ipairs(theme[background]) do
    vim.g["terminal_color_" .. (i - 1)] = color
  end

  if family == "cyberdream" then
    vim.opt.fillchars:append({
      horiz = " ",
      horizup = " ",
      horizdown = " ",
      vert = " ",
      vertleft = " ",
      vertright = " ",
      verthoriz = " ",
      eob = " ",
    })
  else
    vim.opt.fillchars:remove({ "horiz", "horizup", "horizdown", "vert", "vertleft", "vertright", "verthoriz", "eob" })
  end
end
