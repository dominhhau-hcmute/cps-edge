permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.onCall };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };
