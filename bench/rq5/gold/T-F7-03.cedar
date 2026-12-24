permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 480 && context.minute < 1020 && context.accessMinute >= 480 && context.accessMinute < 1020 };
