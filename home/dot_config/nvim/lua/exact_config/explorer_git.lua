local fs = vim.fs
local M = {}

-- A folder takes the most significant status of the changes below it.
local highlights = { "Comment", "DiagnosticWarn", "Added", "Changed", "Removed", "DiagnosticError" }
local codes = { A = 3, C = 3, M = 4, R = 4, T = 4, D = 5, U = 6 }
local special_codes = { ["!!"] = 1, ["??"] = 2, AA = 6, DD = 6 }

local function parse_status(root, output)
  local ranks = {}
  local function mark(path, rank)
    while path ~= root and rank > (ranks[path] or 0) do
      ranks[path] = rank
      path = fs.dirname(path)
    end
  end

  local records = output:gmatch("[^%z]+")
  for record in records do
    local code = record:sub(1, 2)
    local relative_path = record:sub(4):gsub("/$", "")
    local path = fs.joinpath(root, relative_path)
    local rank = special_codes[code] or math.max(codes[code:sub(1, 1)] or 0, codes[code:sub(2, 2)] or 0)
    if code == "!!" then
      ranks[path] = ranks[path] or rank
    else
      mark(path, rank)
    end

    -- In NUL-delimited output the old name follows the new name.
    if code:find("[RC]") then
      local old_path = records()
      if old_path and code:find("R", 1, true) then
        mark(fs.dirname(fs.joinpath(root, old_path)), rank)
      end
    end
  end

  return vim.tbl_map(function(rank)
    return highlights[rank]
  end, ranks)
end

function M.status(root, callback)
  vim.system(
    {
      "git",
      "--no-optional-locks",
      "-C",
      root,
      "status",
      "--porcelain=v1",
      "-z",
      "--untracked-files=all",
      "--ignored=matching",
    },
    {},
    vim.schedule_wrap(function(result)
      callback(result.code == 0 and parse_status(root, result.stdout) or {})
    end)
  )
end

return M
