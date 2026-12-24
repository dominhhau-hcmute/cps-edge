permit (
  principal,
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1020 };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.dayType == "off" };
