/**
 * 台股收益統計網頁 - Google Apps Script 後端 (Code.js)
 *
 * 使用方式：
 * 1. 開啟你的 Google 試算表 -> 上方選單「擴充功能」->「Apps Script」
 * 2. 將此檔案全部內容貼入編輯器並儲存
 * 3. 點選左側齒輪「專案設定」->「指令碼屬性」->「新增指令碼屬性」：
 *    - 屬性：`API_KEY`
 *    - 值：填入與本機 `.streamlit/secrets.toml` 中相同的 `API_KEY`
 * 4. 點選右上角「部署」->「新增部署作業」（或管理部署作業更新版本）
 *    - 類型：網頁應用程式 (Web app)
 *    - 執行身分：我 (Me)
 *    - 誰可以存取：所有人 (Anyone)
 * 5. 確認部署後的網址與 `.streamlit/secrets.toml` 中的 `GAS_WEB_APP_URL` 一致
 *
 * 預設密碼（首次連線會自動建立 Users 與 Holdings 工作表）：
 * - H (U1) 預設密碼：1234
 * - ALL 預設密碼：all1234
 * （登入後可在網頁左側欄「帳號與暱稱設定」中隨時修改暱稱與密碼）
 */

const SHEET_USERS = 'Users';
const SHEET_HOLDINGS = 'Holdings';

// 強制從 Apps Script「專案設定 -> 指令碼屬性」讀取 API_KEY（不將金鑰寫死在程式碼內）
function getExpectedApiKey_() {
  const propKey = PropertiesService.getScriptProperties().getProperty('API_KEY');
  return propKey ? String(propKey).trim() : '';
}

function verifyApiKey_(providedKey) {
  const expected = getExpectedApiKey_();
  if (!expected) {
    return '伺服器尚未設定 API_KEY：請在 Apps Script「專案設定 -> 指令碼屬性」新增 API_KEY，並填入與 .streamlit/secrets.toml 相同的值。';
  }
  if (String(providedKey || '').trim() !== expected) {
    return 'Unauthorized: API_KEY 不正確';
  }
  return '';
}

function getPasswordSalt_() {
  const props = PropertiesService.getScriptProperties();
  let salt = props.getProperty('PASSWORD_SALT');
  if (!salt) {
    salt = Utilities.getUuid();
    props.setProperty('PASSWORD_SALT', salt);
  }
  return salt;
}

function sha256_(text) {
  const salted = getPasswordSalt_() + ':' + String(text || '');
  const raw = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, salted, Utilities.Charset.UTF_8);
  return raw.map(function (b) {
    const v = (b < 0 ? b + 256 : b).toString(16);
    return v.length === 1 ? '0' + v : v;
  }).join('');
}

function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function nowIso_() {
  return new Date().toISOString();
}

function getSpreadsheet_() {
  return SpreadsheetApp.getActiveSpreadsheet();
}

function ensureInitialized_() {
  const ss = getSpreadsheet_();
  if (!ss) {
    throw new Error('找不到綁定的 Google 試算表，請從試算表的「擴充功能 -> Apps Script」建立此腳本。');
  }

  let usersSheet = ss.getSheetByName(SHEET_USERS);
  if (!usersSheet) {
    usersSheet = ss.insertSheet(SHEET_USERS);
  }
  if (usersSheet.getLastRow() === 0) {
    usersSheet.appendRow(['user_id', 'nickname', 'need_password', 'password_hash', 'updated_at']);
    usersSheet.getRange('A:B').setNumberFormat('@');
    usersSheet.setFrozenRows(1);
  }
  if (usersSheet.getLastRow() === 1) {
    const ts = nowIso_();
    usersSheet.appendRow(['U1', 'H', true, sha256_('1234'), ts]);
    usersSheet.appendRow(['U2', '成員2', false, '', ts]);
    usersSheet.appendRow(['U3', '成員3', false, '', ts]);
    usersSheet.appendRow(['ALL', 'ALL', true, sha256_('all1234'), ts]);
    usersSheet.getRange('A2:B5').setNumberFormat('@');
  }

  let holdingsSheet = ss.getSheetByName(SHEET_HOLDINGS);
  if (!holdingsSheet) {
    holdingsSheet = ss.insertSheet(SHEET_HOLDINGS);
  }
  if (holdingsSheet.getLastRow() === 0) {
    holdingsSheet.appendRow(['id', 'user_id', 'stock_code', 'stock_name', 'shares', 'avg_cost', 'note', 'updated_at']);
    holdingsSheet.getRange('A:D').setNumberFormat('@');
    holdingsSheet.setFrozenRows(1);
  } else {
    // 確保股票代號欄位維持純文字格式，避免 0050 變成 50
    holdingsSheet.getRange('C:C').setNumberFormat('@');
  }

  return { ss: ss, usersSheet: usersSheet, holdingsSheet: holdingsSheet };
}

function readUsers_(usersSheet) {
  const lastRow = usersSheet.getLastRow();
  if (lastRow <= 1) return [];
  const values = usersSheet.getRange(2, 1, lastRow - 1, 5).getValues();
  const displayValues = usersSheet.getRange(2, 1, lastRow - 1, 2).getDisplayValues();
  const users = [];
  for (let i = 0; i < values.length; i++) {
    const userId = String(displayValues[i][0] || values[i][0] || '').trim();
    if (!userId) continue;
    const nickname = String(displayValues[i][1] || values[i][1] || userId).trim();
    const needPasswordRaw = values[i][2];
    const needPassword = needPasswordRaw === true || String(needPasswordRaw).toUpperCase() === 'TRUE';
    const passwordHash = String(values[i][3] || '').trim();
    users.push({
      rowIndex: i + 2,
      user_id: userId,
      nickname: nickname,
      need_password: needPassword,
      password_hash: passwordHash,
      updated_at: String(values[i][4] || '')
    });
  }
  return users;
}

function sanitizeUsers_(users) {
  return users.map(function (u) {
    return {
      user_id: u.user_id,
      nickname: u.nickname,
      need_password: u.need_password
    };
  });
}

function readHoldings_(holdingsSheet) {
  const lastRow = holdingsSheet.getLastRow();
  if (lastRow <= 1) return [];
  const values = holdingsSheet.getRange(2, 1, lastRow - 1, 8).getValues();
  const displayCols = holdingsSheet.getRange(2, 1, lastRow - 1, 4).getDisplayValues();
  const rows = [];
  for (let i = 0; i < values.length; i++) {
    const id = String(displayCols[i][0] || values[i][0] || '').trim();
    const userId = String(displayCols[i][1] || values[i][1] || '').trim();
    const stockCode = String(displayCols[i][2] || values[i][2] || '').trim().toUpperCase();
    if (!id || !userId || !stockCode) continue;
    rows.push({
      rowIndex: i + 2,
      id: id,
      user_id: userId,
      stock_code: stockCode,
      stock_name: String(displayCols[i][3] || values[i][3] || '').trim(),
      shares: Number(values[i][4]) || 0,
      avg_cost: Number(values[i][5]) || 0,
      note: String(values[i][6] || '').trim(),
      updated_at: String(values[i][7] || '')
    });
  }
  return rows;
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    const authErr = verifyApiKey_(params.api_key);
    if (authErr) {
      return jsonResponse_({ ok: false, error: authErr });
    }
    const action = params.action || 'ping';
    if (action === 'ping') {
      const init = ensureInitialized_();
      return jsonResponse_({
        ok: true,
        status: 'connected',
        spreadsheet_name: init.ss.getName(),
        spreadsheet_id: init.ss.getId(),
        sheets: [SHEET_USERS, SHEET_HOLDINGS],
        server_time: nowIso_()
      });
    }
    return jsonResponse_({ ok: false, error: 'Unsupported GET action: ' + action });
  } catch (err) {
    return jsonResponse_({ ok: false, error: err && err.message ? err.message : String(err) });
  }
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : '{}';
    const req = JSON.parse(raw);

    const authErr = verifyApiKey_(req && req.api_key);
    if (authErr) {
      return jsonResponse_({ ok: false, error: authErr });
    }

    const action = req.action || '';
    const init = ensureInitialized_();
    const ss = init.ss;
    const usersSheet = init.usersSheet;
    const holdingsSheet = init.holdingsSheet;

    if (action === 'ping') {
      return jsonResponse_({
        ok: true,
        status: 'connected',
        spreadsheet_name: ss.getName(),
        spreadsheet_id: ss.getId(),
        sheets: [SHEET_USERS, SHEET_HOLDINGS],
        server_time: nowIso_()
      });
    }

    if (action === 'list_users') {
      const users = readUsers_(usersSheet);
      return jsonResponse_({ ok: true, users: sanitizeUsers_(users) });
    }

    if (action === 'login') {
      const userId = String(req.user_id || '').trim();
      const password = String(req.password || '');
      const users = readUsers_(usersSheet);
      const target = users.find(function (u) { return u.user_id === userId; });
      if (!target) {
        return jsonResponse_({ ok: false, error: '找不到此使用者帳號' });
      }
      if (target.need_password) {
        if (!password) {
          return jsonResponse_({ ok: false, error: '請輸入密碼' });
        }
        if (sha256_(password) !== target.password_hash) {
          return jsonResponse_({ ok: false, error: '密碼錯誤，請再試一次' });
        }
      }
      return jsonResponse_({
        ok: true,
        user: {
          user_id: target.user_id,
          nickname: target.nickname,
          need_password: target.need_password
        }
      });
    }

    if (action === 'update_nickname') {
      lock.waitLock(10000);
      const userId = String(req.user_id || '').trim();
      const newNickname = String(req.new_nickname || '').trim();
      if (!newNickname) {
        return jsonResponse_({ ok: false, error: '暱稱不可為空白' });
      }
      if (userId === 'ALL') {
        return jsonResponse_({ ok: false, error: 'ALL 總覽帳號名稱固定為 ALL，不可修改' });
      }
      if (newNickname.toUpperCase() === 'ALL') {
        return jsonResponse_({ ok: false, error: '個人暱稱不可設為 ALL' });
      }
      const users = readUsers_(usersSheet);
      const target = users.find(function (u) { return u.user_id === userId; });
      if (!target) {
        return jsonResponse_({ ok: false, error: '找不到使用者' });
      }
      const dup = users.find(function (u) {
        return u.user_id !== userId && u.nickname.toLowerCase() === newNickname.toLowerCase();
      });
      if (dup) {
        return jsonResponse_({ ok: false, error: '此暱稱已被其他成員使用，請換一個' });
      }
      const ts = nowIso_();
      usersSheet.getRange(target.rowIndex, 2).setNumberFormat('@').setValue(newNickname);
      usersSheet.getRange(target.rowIndex, 5).setValue(ts);
      return jsonResponse_({
        ok: true,
        user: {
          user_id: target.user_id,
          nickname: newNickname,
          need_password: target.need_password
        }
      });
    }

    if (action === 'update_password') {
      lock.waitLock(10000);
      const userId = String(req.user_id || '').trim();
      const oldPassword = String(req.old_password || '');
      const newPassword = String(req.new_password || '');
      if (!newPassword || newPassword.length < 4) {
        return jsonResponse_({ ok: false, error: '新密碼長度至少需 4 個字元' });
      }
      const users = readUsers_(usersSheet);
      const target = users.find(function (u) { return u.user_id === userId; });
      if (!target) {
        return jsonResponse_({ ok: false, error: '找不到使用者' });
      }
      if (!target.need_password) {
        return jsonResponse_({ ok: false, error: '此帳號不需設定密碼' });
      }
      if (sha256_(oldPassword) !== target.password_hash) {
        return jsonResponse_({ ok: false, error: '舊密碼不正確' });
      }
      const ts = nowIso_();
      usersSheet.getRange(target.rowIndex, 4).setValue(sha256_(newPassword));
      usersSheet.getRange(target.rowIndex, 5).setValue(ts);
      return jsonResponse_({ ok: true });
    }

    if (action === 'list_holdings') {
      const userId = String(req.user_id || '').trim();
      const users = readUsers_(usersSheet);
      const allHoldings = readHoldings_(holdingsSheet);
      const filtered = (userId === 'ALL')
        ? allHoldings
        : allHoldings.filter(function (h) { return h.user_id === userId; });
      const cleanHoldings = filtered.map(function (h) {
        return {
          id: h.id,
          user_id: h.user_id,
          stock_code: h.stock_code,
          stock_name: h.stock_name,
          shares: h.shares,
          avg_cost: h.avg_cost,
          note: h.note,
          updated_at: h.updated_at
        };
      });
      return jsonResponse_({
        ok: true,
        users: sanitizeUsers_(users),
        holdings: cleanHoldings
      });
    }

    if (action === 'add_holding') {
      lock.waitLock(10000);
      const userId = String(req.user_id || '').trim();
      const stockCode = String(req.stock_code || '').trim().toUpperCase();
      const stockName = String(req.stock_name || '').trim();
      const shares = Number(req.shares);
      const avgCost = Number(req.avg_cost);
      const note = String(req.note || '').trim();

      if (!userId || userId === 'ALL') {
        return jsonResponse_({ ok: false, error: '新增持股時請指定個人帳號 (U1/U2/U3)' });
      }
      if (!stockCode) {
        return jsonResponse_({ ok: false, error: '請輸入股票代號' });
      }
      if (!(shares > 0) || !(avgCost > 0)) {
        return jsonResponse_({ ok: false, error: '股數與買入均價必須大於 0' });
      }

      const id = Utilities.getUuid();
      const ts = nowIso_();
      const nextRow = holdingsSheet.getLastRow() + 1;
      holdingsSheet.getRange(nextRow, 1, 1, 4).setNumberFormat('@');
      holdingsSheet.getRange(nextRow, 1, 1, 8).setValues([[
        id, userId, stockCode, stockName, shares, avgCost, note, ts
      ]]);

      return jsonResponse_({
        ok: true,
        holding: {
          id: id,
          user_id: userId,
          stock_code: stockCode,
          stock_name: stockName,
          shares: shares,
          avg_cost: avgCost,
          note: note,
          updated_at: ts
        }
      });
    }

    if (action === 'update_holding') {
      lock.waitLock(10000);
      const id = String(req.id || '').trim();
      const requesterId = String(req.requester_id || '').trim();
      const stockCode = String(req.stock_code || '').trim().toUpperCase();
      const stockName = String(req.stock_name || '').trim();
      const shares = Number(req.shares);
      const avgCost = Number(req.avg_cost);
      const note = String(req.note || '').trim();

      if (!id || !stockCode || !(shares > 0) || !(avgCost > 0)) {
        return jsonResponse_({ ok: false, error: '請確認股票代號、股數與買入均價皆正確' });
      }

      const rows = readHoldings_(holdingsSheet);
      const target = rows.find(function (r) { return r.id === id; });
      if (!target) {
        return jsonResponse_({ ok: false, error: '找不到這筆持股紀錄' });
      }
      if (requesterId !== 'ALL' && target.user_id !== requesterId) {
        return jsonResponse_({ ok: false, error: '沒有權限修改其他人的持股' });
      }

      const targetUserId = (requesterId === 'ALL' && req.user_id) ? String(req.user_id).trim() : target.user_id;
      const ts = nowIso_();
      holdingsSheet.getRange(target.rowIndex, 1, 1, 4).setNumberFormat('@');
      holdingsSheet.getRange(target.rowIndex, 2, 1, 7).setValues([[
        targetUserId, stockCode, stockName, shares, avgCost, note, ts
      ]]);

      return jsonResponse_({ ok: true });
    }

    if (action === 'delete_holding') {
      lock.waitLock(10000);
      const id = String(req.id || '').trim();
      const requesterId = String(req.requester_id || '').trim();
      const rows = readHoldings_(holdingsSheet);
      const target = rows.find(function (r) { return r.id === id; });
      if (!target) {
        return jsonResponse_({ ok: false, error: '找不到這筆持股紀錄' });
      }
      if (requesterId !== 'ALL' && target.user_id !== requesterId) {
        return jsonResponse_({ ok: false, error: '沒有權限刪除其他人的持股' });
      }
      holdingsSheet.deleteRow(target.rowIndex);
      return jsonResponse_({ ok: true });
    }

    return jsonResponse_({ ok: false, error: '未知的 action: ' + action });
  } catch (err) {
    return jsonResponse_({ ok: false, error: err && err.message ? err.message : String(err) });
  } finally {
    try {
      lock.releaseLock();
    } catch (ignore) {}
  }
}
