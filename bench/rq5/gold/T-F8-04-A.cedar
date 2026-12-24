permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };
