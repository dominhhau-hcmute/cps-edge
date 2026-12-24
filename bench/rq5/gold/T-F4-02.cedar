permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (!context.atHome) && context.minute >= 480 && context.minute < 1020 };
