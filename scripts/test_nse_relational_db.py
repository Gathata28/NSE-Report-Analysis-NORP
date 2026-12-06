# Portable project root: set NORP_ROOT to override when invoked outside the repository.
from pathlib import Path as _Path
import os as _os
PROJECT_ROOT = _Path(_os.environ.get('NORP_ROOT', _Path(__file__).resolve().parents[1]))

from pathlib import Path
import json
from norp_db import connect
BASE=Path(__import__('os').environ.get('NORP_ROOT', Path(__file__).resolve().parents[1]))
ROOT=BASE/'data'/'indexes' if (BASE/'data'/'indexes'/'nse_reports_archive.sqlite').exists() else BASE
DB=ROOT/'nse_reports_archive.sqlite'
con=connect(DB)
checks={}
checks['foreign_key_violations']=con.execute('PRAGMA foreign_key_check').fetchall()
checks['reports']=con.execute('SELECT COUNT(*) FROM report').fetchone()[0]
checks['sources']=con.execute('SELECT COUNT(*) FROM report_source').fetchone()[0]
checks['validations']=con.execute('SELECT COUNT(*) FROM report_validation').fetchone()[0]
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
checks['market_clean_rows']=con.execute('SELECT COUNT(*) FROM market_clean').fetchone()[0]
checks['market_sector_view_rows']=con.execute('SELECT COUNT(*) FROM vw_market_sector_panel').fetchone()[0]
checks['market_license_unverified']=con.execute("SELECT COUNT(*) FROM market_dataset WHERE rights_status='license_unverified'").fetchone()[0]
checks['report_period_end_null_rate']=con.execute("SELECT COALESCE(1.0 * SUM(report_period_end IS NULL) / NULLIF(COUNT(*), 0), 0) FROM report").fetchone()[0]
checks['unknown_issuers']=con.execute("SELECT COUNT(*) FROM issuer WHERE canonical_name='Unknown issuer'").fetchone()[0]
checks['pending_validation']=con.execute("SELECT COUNT(*) FROM report_validation WHERE verification_status LIKE '%pending%'").fetchone()[0]
checks['extreme_changes_without_anomaly']=con.execute("""
    SELECT COUNT(*) FROM market_observation o
    WHERE ABS(o.change_percent) > 50
      AND NOT EXISTS (SELECT 1 FROM market_data_anomaly a WHERE a.observation_id=o.observation_id)
""").fetchone()[0]
checks['failed_checks']=[k for k,v in checks.items() if (isinstance(v,int) and v<0) or (isinstance(v,list) and v)]
if checks['foreign_key_violations'] or checks['duplicate_report_ids'] or checks['orphan_sources'] or checks['orphan_validations']:
    checks['failed_checks'].append('relational_integrity')
if checks['market_clean_rows'] != checks['market_price_view_rows']:
    checks['failed_checks'].append('market_clean_view_mismatch')
if checks['report_period_end_null_rate'] > 0.10:
    checks['failed_checks'].append('report_period_end_null_rate')
if checks['duplicate_report_ids'] or checks['unknown_issuers'] or checks['pending_validation'] or checks['extreme_changes_without_anomaly']:
    checks['failed_checks'].append('quality_threshold')
print(json.dumps(checks,indent=2))
if checks['failed_checks']:
    raise SystemExit(1)
con.close()
