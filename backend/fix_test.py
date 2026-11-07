with open('tests/test_pipeline.py', 'r') as f:
    content = f.read()
count = content.count('selected_value="01/15/1980"],')
content = content.replace(
    'selected_value="01/15/1980"],',
    'selected_value="01/15/1980",\n                            source_references=[SourceReference(source_reference=f"upload:{upload_id}", raw_text="Patient DOB: 01/15/1980.")],'
)
with open('tests/test_pipeline.py', 'w') as f:
    f.write(content)
print(f'Replaced {count} occurrences')
