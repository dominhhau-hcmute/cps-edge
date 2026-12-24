permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.onCall };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.minute < 360 };
