import SwiftUI

/// Pick a size and place the order.
struct OrderView: View {
    @State private var size = "Medium"
    @State private var placed = false

    var body: some View {
        VStack(spacing: 20) {
            Text("Flat white")
                .font(.title.bold())
            Picker("Size", selection: $size) {
                ForEach(["Small", "Medium", "Large"], id: \.self) { Text($0) }
            }
            .pickerStyle(.segmented)
            Text("Total: $4.50")
                .font(.headline)

            Button("Place order") {
                placed = true
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .tint(.green)

            if placed {
                Text("Thanks! Your coffee is on its way.")
                    .foregroundStyle(.secondary)
            }
            Spacer()
        }
        .padding(24)
        .navigationTitle("Order")
    }
}
