"""
Binance USDⓈ-M Futures adaptörü.

Spot'tan farkı: gerçek SHORT pozisyon açabilir (açığa satış), kaldıraç kullanır,
TP/SL için ayrı STOP_MARKET + TAKE_PROFIT_MARKET (closePosition) emirleri asar.

Aynı OrderExecutionPort'u uygular → use case / app_factory için spot ile değiştirilebilir.
"""
