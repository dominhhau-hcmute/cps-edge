permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.onCall };

permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall };
