# Portable project root: set NORP_ROOT to override when invoked outside the repository.
from pathlib import Path as _Path
import os as _os
PROJECT_ROOT = _Path(_os.environ.get('NORP_ROOT', _Path(__file__).resolve().parents[1]))

from pathlib import Path
import hashlib, sqlite3, json
BASE=Path(__import__('os').environ.get('NORP_ROOT', Path(__file__).resolve().parents[1]))
ROOT=BASE/'data'/'indexes' if (BASE/'data'/'indexes'/'nse_reports_archive.sqlite').exists() else BASE
DB=ROOT/'nse_reports_archive.sqlite'
con=sqlite3.connect(DB)
con.execute('PRAGMA foreign_keys=ON')
checks={}
checks['foreign_keys_enabled']=con.execute('PRAGMA foreign_keys').fetchone()[0]
checks['foreign_key_violations']=con.execute('PRAGMA foreign_key_check').fetchall()
checks['reports']=con.execute('SELECT COUNT(*) FROM report').fetchone()[0]
checks['reports_without_period_end']=con.execute('SELECT COUNT(*) FROM report WHERE report_period_end IS NULL').fetchone()[0]
checks['report_period_null_rate']=checks['reports_without_period_end']/checks['reports'] if checks['reports'] else 0
checks['inferred_periods_without_source']=con.execute("SELECT COUNT(*) FROM report WHERE report_period_end IS NOT NULL AND date_source IS NULL").fetchone()[0]
checks['reports_with_invalid_period_range']=con.execute('SELECT COUNT(*) FROM report WHERE report_period_start > report_period_end').fetchone()[0]
checks['unknown_issuers']=con.execute("SELECT COUNT(*) FROM issuer WHERE lower(trim(canonical_name))='unknown issuer'").fetchone()[0]
checks['sources']=con.execute('SELECT COUNT(*) FROM report_source').fetchone()[0]
checks['validations']=con.execute('SELECT COUNT(*) FROM report_validation').fetchone()[0]
checks['pending_validation_count']=con.execute("SELECT COUNT(*) FROM report_validation WHERE lower(verification_status) LIKE '%pending%'").fetchone()[0]
checks['local_files']=con.execute('SELECT COUNT(*) FROM report_file').fetchone()[0]
checks['qualitative_rows']=con.execute('SELECT COUNT(*) FROM report_qualitative').fetchone()[0]
checks['fact_rows']=con.execute('SELECT COUNT(*) FROM report_fact').fetchone()[0]
checks['open_gaps']=con.execute("SELECT COUNT(*) FROM coverage_gap WHERE status='open'").fetchone()[0]
checks['duplicate_report_ids']=con.execute('SELECT COUNT(*) FROM (SELECT report_id FROM report GROUP BY report_id HAVING COUNT(*)>1)').fetchone()[0]
checks['orphan_sources']=con.execute('SELECT COUNT(*) FROM report_source s LEFT JOIN report r ON r.report_id=s.report_id WHERE r.report_id IS NULL').fetchone()[0]
checks['orphan_validations']=con.execute('SELECT COUNT(*) FROM report_validation v LEFT JOIN report r ON r.report_id=v.report_id WHERE r.report_id IS NULL').fetchone()[0]
checks['view_catalog_rows']=con.execute('SELECT COUNT(*) FROM vw_report_catalog').fetchone()[0]
checks['view_core_rows']=con.execute('SELECT COUNT(*) FROM vw_periodic_core_reports').fetchone()[0]
checks['unresolved_fact_rows']=con.execute("SELECT COUNT(*) FROM report_fact WHERE quality_status='needs_review'").fetchone()[0]
checks['ocr_pages']=con.execute("SELECT COUNT(*) FROM report_text WHERE extraction_method='tesseract-ocr'").fetchone()[0]
checks['market_datasets']=con.execute('SELECT COUNT(*) FROM market_dataset').fetchone()[0]
checks['market_files']=con.execute('SELECT COUNT(*) FROM market_import_file').fetchone()[0]
checks['market_observations']=con.execute('SELECT COUNT(*) FROM market_observation').fetchone()[0]
checks['market_sector_rows']=con.execute('SELECT COUNT(*) FROM market_sector_classification').fetchone()[0]
checks['market_anomalies']=con.execute('SELECT COUNT(*) FROM market_data_anomaly').fetchone()[0]
checks['market_price_view_rows']=con.execute('SELECT COUNT(*) FROM vw_market_price_panel').fetchone()[0]
checks['market_clean_duplicate_pairs']=con.execute('SELECT COUNT(*) FROM (SELECT ticker,trading_date FROM market_clean GROUP BY ticker,trading_date HAVING COUNT(*)>1)').fetchone()[0]
checks['unflagged_change_percent_outliers']=con.execute("""
    SELECT COUNT(*) FROM market_observation o
    WHERE abs(o.change_percent)>50
      AND NOT EXISTS (SELECT 1 FROM market_data_anomaly a WHERE a.observation_id=o.observation_id)
""").fetchone()[0]
checks['unflagged_conflicting_duplicate_pairs']=con.execute("""
    SELECT COUNT(*) FROM (
      SELECT o.ticker,o.trading_date
      FROM market_observation o
      GROUP BY o.ticker,o.trading_date
      HAVING COUNT(DISTINCT o.day_price)>1
        AND NOT EXISTS (
          SELECT 1 FROM market_clean c
          JOIN market_data_anomaly a ON a.observation_id=c.observation_id
          WHERE c.ticker=o.ticker AND c.trading_date=o.trading_date
            AND a.anomaly_type='conflicting_duplicate'
        )
    )
""").fetchone()[0]
checks['market_sector_view_rows']=con.execute('SELECT COUNT(*) FROM vw_market_sector_panel').fetchone()[0]
checks['market_license_unverified']=con.execute("SELECT COUNT(*) FROM market_dataset WHERE rights_status='license_unverified'").fetchone()[0]
checks['failed_checks']=[]
for key in ('foreign_key_violations','inferred_periods_without_source','reports_with_invalid_period_range',
            'unknown_issuers','pending_validation_count','market_clean_duplicate_pairs',
            'unflagged_change_percent_outliers','unflagged_conflicting_duplicate_pairs'):
    if checks[key]:
        checks['failed_checks'].append(key)
if checks['foreign_keys_enabled'] != 1:
    checks['failed_checks'].append('foreign_keys_enabled')
if checks['report_period_null_rate'] > 0.10:
    checks['failed_checks'].append('report_period_null_rate')
print(json.dumps(checks,indent=2))
if checks['failed_checks'] or checks['duplicate_report_ids'] or checks['orphan_sources'] or checks['orphan_validations']:
    raise SystemExit(1)
con.close()
