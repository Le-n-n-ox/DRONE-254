export function LogPanel({ lines }: { lines: string[] }) {
  return (
    <div id="log">
      {lines.map((line, index) => (
        <div key={`${index}-${line}`}>{line}</div>
      ))}
    </div>
  );
}