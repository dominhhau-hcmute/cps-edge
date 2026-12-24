permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && (!context.atHome) && context.minute >= 600 && context.minute < 1080 };
