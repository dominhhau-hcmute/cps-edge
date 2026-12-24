permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.accessMinute >= 540 && context.accessMinute < 720 };
