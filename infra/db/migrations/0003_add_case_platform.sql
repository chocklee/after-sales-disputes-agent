-- case 增加电商平台（platform）：订单所属平台（amazon/ebay/shopee/...），列表展示 + 筛选
ALTER TABLE cases ADD COLUMN platform VARCHAR(32);
CREATE INDEX idx_cases_platform ON cases (platform);
