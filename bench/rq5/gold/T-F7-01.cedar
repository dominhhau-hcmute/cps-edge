permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.accessMinute >= 480 && context.accessMinute < 1020 };
