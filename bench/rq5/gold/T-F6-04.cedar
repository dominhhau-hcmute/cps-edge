permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1020 };

permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1020 };

forbid (
  principal in Role::"customer",
  action == Action::"read",
  resource
);
