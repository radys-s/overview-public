-- Overview: round the shell's own surfaces (notification toasts, menus) without
-- rounding app windows. The shell reads decoration:rounding for its corners,
-- and the rule below keeps every window square, as the no-gaps toggle wants.
-- Required after the toggles in hyprland.lua, since window-no-gaps sets rounding = 0.
hl.config({
  decoration = {
    rounding = 10,
    rounding_power = 3,
  },
})
hl.window_rule({
  name = "overview-square-windows",
  match = { class = ".*" },
  rounding = 0,
})

-- The shell drops toasts below the bar by half of general:gaps_out. Give it a gap
-- to read while every workspace keeps the no-gaps look.
hl.config({ general = { gaps_out = 20 } })
hl.workspace_rule({ workspace = "r[1-2147483647]", gaps_out = 0 })
hl.workspace_rule({ workspace = "s[true]", gaps_out = 0 })
