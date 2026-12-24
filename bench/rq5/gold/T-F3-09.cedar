permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 540 && context.minute < 1020 };

permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall && context.minute >= 480 && context.minute < 1200 };
