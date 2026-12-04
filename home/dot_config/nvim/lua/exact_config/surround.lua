local M = {}
local api = vim.api
local pairs = {
  ["("] = { "(", ")", padded = true },
  [")"] = { "(", ")" },
  b = { "(", ")" },
  ["["] = { "[", "]", padded = true },
  ["]"] = { "[", "]" },
  r = { "[", "]" },
  ["{"] = { "{", "}", padded = true },
  ["}"] = { "{", "}" },
  B = { "{", "}" },
  ["<"] = { "<", ">", padded = true },
  [">"] = { "<", ">" },
  a = { "<", ">" },
  ['"'] = { '"', '"' },
  ["'"] = { "'", "'" },
  ["`"] = { "`", "`" },
}
local selection

local function input()
  local key = vim.fn.getcharstr()
  return pairs[key]
end

local function add(first, last, pair)
  if not pair then
    return
  end
  local left = pair[1] .. (pair.padded and " " or "")
  local right = (pair.padded and " " or "") .. pair[2]
  api.nvim_buf_set_text(0, last[1], last[2], last[1], last[2], { right })
  vim.cmd.undojoin()
  api.nvim_buf_set_text(0, first[1], first[2], first[1], first[2], { left })
  api.nvim_win_set_cursor(0, { first[1] + 1, first[2] })
end

local function bounds(from, to, mode)
  local region = vim.fn.getregionpos(from, to, { type = mode })
  if #region == 0 then
    return
  end
  local first, last = region[1][1], region[#region][2]
  local line = api.nvim_buf_get_lines(0, last[2] - 1, last[2], false)[1]
  local finish = #line
  if mode ~= "V" and last[3] <= #line then
    finish = last[3] + vim.str_utf_end(line, last[3])
  end
  local start = mode == "V" and (api.nvim_buf_get_lines(0, first[2] - 1, first[2], false)[1]:find("%S") or 1)
    or first[3]
  return { first[2] - 1, math.min(start - 1, #api.nvim_buf_get_lines(0, first[2] - 1, first[2], false)[1]) }, {
    last[2] - 1,
    finish,
  }
end

function M.add_operator(mode)
  local first, last = bounds(vim.fn.getpos("'["), vim.fn.getpos("']"), mode == "line" and "V" or "v")
  selection = selection or input()
  if first then
    add(first, last, selection)
  end
end

local function add_motion()
  selection = nil
  vim.go.operatorfunc = "v:lua.require'config.surround'.add_operator"
  return "g@"
end

vim.keymap.set("n", "ys", add_motion, { expr = true, desc = "Add Surround" })
vim.keymap.set("n", "yss", function()
  return add_motion() .. "_"
end, { expr = true, desc = "Surround Line" })
vim.keymap.set("x", "S", function()
  local mode = vim.fn.mode()
  local first, last = bounds(vim.fn.getpos("v"), vim.fn.getpos("."), mode == "V" and "V" or "v")
  vim.cmd.normal({ args = { vim.keycode("<Esc>") }, bang = true })
  if first then
    add(first, last, input())
  end
end, { desc = "Surround Selection" })

local function quote_bounds(quote, cursor)
  local line = api.nvim_get_current_line()
  local open
  for col = 1, #line do
    if line:sub(col, col) == quote and #(line:sub(1, col - 1):match("\\*$") or "") % 2 == 0 then
      if open and open <= cursor[2] + 1 and col >= cursor[2] + 1 then
        return { cursor[1], open }, { cursor[1], col }
      end
      open = not open and col or nil
    end
  end
end

local function surround_bounds(pair)
  local cursor = api.nvim_win_get_cursor(0)
  if pair[1] == pair[2] then
    return quote_bounds(pair[1], cursor)
  end
  local begin, finish = "\\V" .. pair[1], "\\V" .. pair[2]
  local left = vim.fn.searchpairpos(begin, "", finish, "bcnW")
  if left[1] == 0 then
    return
  end
  api.nvim_win_set_cursor(0, { left[1], left[2] - 1 })
  local right = vim.fn.searchpairpos(begin, "", finish, "nW")
  api.nvim_win_set_cursor(0, cursor)
  if right[1] > 0 and (right[1] > cursor[1] or (right[1] == cursor[1] and right[2] > cursor[2])) then
    return left, right
  end
end

local function change(replace)
  local pair = input()
  if not pair then
    return
  end
  local left, right = surround_bounds(pair)
  if not left then
    return
  end
  local new = replace and input() or { "", "" }
  if not new then
    return
  end
  local left_line = api.nvim_buf_get_lines(0, left[1] - 1, left[1], false)[1]
  local right_line = api.nvim_buf_get_lines(0, right[1] - 1, right[1], false)[1]
  local left_end = left[2]
  local right_start = right[2] - 1
  if pair.padded and left_line:sub(left_end + 1, left_end + 1) == " " then
    left_end = left_end + 1
  end
  if pair.padded and right_start > 0 and right_line:sub(right_start, right_start) == " " then
    right_start = right_start - 1
  end
  if left[1] == right[1] then
    right_start = math.max(left_end, right_start)
  end
  api.nvim_buf_set_text(0, right[1] - 1, right_start, right[1] - 1, right[2], { (new.padded and " " or "") .. new[2] })
  vim.cmd.undojoin()
  api.nvim_buf_set_text(0, left[1] - 1, left[2] - 1, left[1] - 1, left_end, { new[1] .. (new.padded and " " or "") })
  api.nvim_win_set_cursor(0, { left[1], left[2] - 1 })
end

vim.keymap.set("n", "ds", function()
  change(false)
end, { desc = "Delete Surround" })
vim.keymap.set("n", "cs", function()
  change(true)
end, { desc = "Change Surround" })

return M
