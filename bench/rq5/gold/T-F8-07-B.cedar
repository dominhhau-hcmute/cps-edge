permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.accessMinute >= 360 && context.accessMinute < 720 };
