permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };
