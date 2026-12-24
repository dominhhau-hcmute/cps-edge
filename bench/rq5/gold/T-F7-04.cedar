permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.accessMinute >= 1080 };
