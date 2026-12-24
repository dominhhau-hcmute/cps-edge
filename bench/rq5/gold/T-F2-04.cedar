permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.minute >= 600 && context.minute < 960 };
