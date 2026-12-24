permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.minute >= 540 && context.minute < 1020 && context.accessMinute >= 540 && context.accessMinute < 1020 };
