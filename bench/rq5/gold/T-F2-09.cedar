permit (
  principal,
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 540 && context.minute < 1020 };
