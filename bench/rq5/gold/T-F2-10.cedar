permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (context.minute >= 360 || context.minute < 0) };
