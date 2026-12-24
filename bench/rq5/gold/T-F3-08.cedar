permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (context.minute < 30 || context.minute >= 1410) };
