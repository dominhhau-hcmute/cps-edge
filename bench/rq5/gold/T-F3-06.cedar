permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1080 };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (!context.onCall) && context.minute >= 1020 && context.minute < 1080 };
